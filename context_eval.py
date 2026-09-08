"""
context_eval.py - the retrieval evaluation set, and the harness that measures
against it.

This file is deliberately FIRST in the build order. Every later piece of the
retrieval layer (lexical index, embeddings, fusion, ranking, packing) is tuned
and accepted against the questions below rather than against intuition, and the
shadow-mode comparison in step 7 replays exactly this set through both the old
tools and the new retriever.

WHAT A QUESTION ASSERTS
  Each EvalQuestion names the URI(s) a correct retrieval must surface, the
  query class the classifier should assign, and the channel that is expected to
  do the work:

    channel="lexical"   - must succeed on the lexical index ALONE, with no
                          embedding model present. Acronyms live here: measured
                          cosine puts "BSM" nearest BinomialTreeModel (0.271)
                          and the correct model only 4th, so acronym retrieval
                          is a lexical guarantee, never a semantic one.
    channel="semantic"  - needs real embeddings; the query deliberately shares
                          no verbatim label text with its target. Skipped when
                          no model is installed (see context_index.fetch-model).
    channel="either"    - hybrid fusion should find it; no channel guarantee.
    channel="none"      - nothing canonical should come back at all (absent
                          models, and non-quant text that must NOT be mistaken
                          for a missing model - see the three-condition
                          research gate).

TARGETS ARE VERIFIED, NOT ASSUMED
  `python context_eval.py build` checks every target URI actually exists in the
  graphs, so a renamed individual fails loudly here instead of silently
  degrading a recall score later.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from dataclasses import dataclass, field, asdict
from typing import Callable, Optional, Sequence

QM = "http://learning.local/quantmodel#"
FIBO_SEC = "https://spec.edmcouncil.org/fibo/ontology/SEC/Debt/ExerciseConventions/"
FIBO_OPT = "https://spec.edmcouncil.org/fibo/ontology/DER/DerivativesContracts/Options/"
FIBO_IRS = "https://spec.edmcouncil.org/fibo/ontology/DER/RateDerivatives/IRSwaps/"
EX = "http://learning.local/example#"
POLICY = "http://learning.local/quantfinance#"


@dataclass(frozen=True)
class EvalQuestion:
    id: str
    query: str
    expected_class: str          # product|model|relationship|evidence|definition|none
    targets: tuple[str, ...]     # acceptable URIs; the first is the primary target
    channel: str                 # lexical|semantic|either|none
    note: str = ""
    visibility: Optional[str] = None   # None => derived; see resolve_visibility
    expect_draft_pointer: bool = False

    @property
    def primary(self) -> Optional[str]:
        return self.targets[0] if self.targets else None


def resolve_visibility(q: EvalQuestion, draft_uris: set[str]) -> str:
    """Which visibility a question should be measured under.

    Only Black-Scholes-Merton is approved today; Heston, SABR, the binomial tree
    and Monte Carlo are NeedsReview drafts. Under `approved_only` - the agent's
    path - a draft model must NOT be retrievable at all, so measuring its recall
    there would score the safety guarantee as a failure.

    So retrieval quality for draft-backed questions is measured under
    `developer_review` (the viewer's path, where drafts are legitimately
    visible), while the separate `ptr-*` questions assert the approved_only
    behaviour: a pointer, and no draft content. Deriving this from the graph
    rather than hardcoding it means a question moves to `approved_only` by
    itself the moment its model is promoted.
    """
    if q.visibility:
        return q.visibility
    return "developer_review" if any(t in draft_uris for t in q.targets) else "approved_only"


# ---------------------------------------------------------------------
# The set. Grouped by what it is testing, not by model.
# ---------------------------------------------------------------------

EVAL_SET: tuple[EvalQuestion, ...] = (
    # --- acronyms and short names: lexical guarantees -----------------
    EvalQuestion("acr-sabr", "SABR", "model", (QM + "SABRModel",), "lexical"),
    EvalQuestion("acr-bsm", "BSM", "model", (QM + "BlackScholesMerton",), "lexical",
                 "Semantic alone puts BinomialTreeModel first; aliases must carry this."),
    EvalQuestion("acr-bs", "Black-Scholes", "model", (QM + "BlackScholesMerton",), "lexical"),
    EvalQuestion("acr-crr", "CRR", "model", (QM + "BinomialTreeModel",), "lexical",
                 "Alias derived from the parenthetical '(Cox-Ross-Rubinstein)'."),
    EvalQuestion("acr-crr-full", "Cox-Ross-Rubinstein", "model", (QM + "BinomialTreeModel",), "lexical"),
    EvalQuestion("acr-mc", "Monte Carlo", "model", (QM + "MonteCarloOptionPricing",), "lexical"),
    EvalQuestion("acr-heston", "Heston", "model", (QM + "HestonModel",), "lexical"),
    EvalQuestion("acr-bsm-merton", "Merton model", "model", (QM + "BlackScholesMerton",), "lexical"),

    # --- paraphrase: no verbatim label overlap ------------------------
    EvalQuestion("par-constvol",
                 "what does the model assume about volatility being constant",
                 "model", (QM + "BlackScholesMerton_ConstantVolatilityAssumption",), "semantic",
                 "Measured cosine 0.647."),
    EvalQuestion("par-noearly",
                 "which technique cannot decide when it is best to exercise ahead of maturity",
                 "model", (QM + "MonteCarloOptionPricing_NoNativeEarlyExerciseLimitation",
                           QM + "BlackScholesMerton_NoEarlyExerciseLimitation"), "semantic"),
    EvalQuestion("par-randomvol",
                 "which approach lets the variance wander on its own random path",
                 "model", (QM + "HestonModel_HestonVarianceDynamicsAssumption",
                           QM + "HestonModel_MeanRevertingVarianceAssumption",
                           QM + "HestonModel"), "semantic"),
    EvalQuestion("par-smile",
                 "why does one fixed number for price swings fail to match quoted market prices",
                 "model", (QM + "BlackScholesMerton_ConstantVolatilityLimitation",), "semantic"),
    EvalQuestion("par-slowconv",
                 "which method needs far more simulated runs to halve its error",
                 "model", (QM + "MonteCarloOptionPricing_ConvergenceRateLimitation",), "semantic"),
    EvalQuestion("par-fitting",
                 "which model is hardest to fit because it has so many interacting parameters",
                 "model", (QM + "HestonModel_CalibrationComplexityLimitation",), "semantic"),
    EvalQuestion("par-tree",
                 "which method walks backwards through a grid of possible future prices",
                 "model", (QM + "BinomialTreeModel", QM + "BinomialTreeModel_BackwardInductionRecursion"), "semantic"),
    EvalQuestion("par-negdens",
                 "which approximation can produce impossible negative probabilities",
                 "model", (QM + "SABRModel_ArbitrageRiskLimitation",), "semantic"),

    # --- ordinary model questions: one hop should answer --------------
    EvalQuestion("mod-bsm-assume", "What does Black-Scholes-Merton assume?", "model",
                 (QM + "BlackScholesMerton",), "either"),
    EvalQuestion("mod-heston-assume", "What does the Heston model assume about volatility?", "model",
                 (QM + "HestonModel",), "either"),
    EvalQuestion("mod-bsm-early", "Does Black-Scholes support American early exercise?", "model",
                 (QM + "BlackScholesMerton",), "either",
                 "Must surface supportsEarlyExercise=false and the NoEarlyExercise limitation."),
    EvalQuestion("mod-american", "Which model handles American early exercise?", "model",
                 (QM + "BinomialTreeModel",), "either"),
    EvalQuestion("mod-sabr-out", "What does SABR actually output?", "model",
                 (QM + "SABRModel", QM + "SABRModel_ImpliedVolatility"), "either",
                 "SABR outputs an implied vol, not a price - a real distinction in the graph."),
    EvalQuestion("mod-heston-params", "What parameters does Heston need calibrating?", "model",
                 (QM + "HestonModel", QM + "HestonModel_InitialVariance",
                  QM + "HestonModel_MeanReversionSpeed", QM + "HestonModel_LongRunVariance",
                  QM + "HestonModel_VolOfVol", QM + "HestonModel_Correlation",
                  QM + "HestonModel_CalibrationComplexityLimitation"), "either",
                 "Targets widened after review: retrieval returns the five calibration "
                 "parameters themselves (v0, kappa, theta, xi, rho), which ARE the answer to "
                 "this question. The original single HestonModel target scored a correct "
                 "result as a miss."),
    EvalQuestion("mod-bsm-inputs", "What inputs does the Black-Scholes formula take?", "model",
                 (QM + "BlackScholesMerton",), "either"),
    EvalQuestion("mod-mc-assume", "What does Monte Carlo option pricing assume?", "model",
                 (QM + "MonteCarloOptionPricing",), "either"),
    EvalQuestion("mod-bsm-impl", "Is there code implementing Black-Scholes?", "model",
                 (QM + "BlackScholesMerton", QM + "BlackScholesMerton_Implementation"), "either"),
    EvalQuestion("mod-sabr-limits", "What are the known limitations of SABR?", "model",
                 (QM + "SABRModel",), "either"),

    # --- relationship questions: may need a second hop ----------------
    EvalQuestion("rel-heston-bsm", "How does Heston relate to Black-Scholes?", "relationship",
                 (QM + "HestonModel", QM + "BlackScholesMerton"), "either"),
    EvalQuestion("rel-tree-bsm", "Is the binomial tree related to Black-Scholes?", "relationship",
                 (QM + "BinomialTreeModel", QM + "BlackScholesMerton"), "either"),
    EvalQuestion("rel-sabr-heston", "SABR versus Heston", "relationship",
                 (QM + "SABRModel", QM + "HestonModel"), "either"),
    EvalQuestion("rel-mc-tree", "Compare Monte Carlo and the binomial tree", "relationship",
                 (QM + "MonteCarloOptionPricing", QM + "BinomialTreeModel"), "either"),
    EvalQuestion("rel-alternatives", "What are the alternatives to Black-Scholes?", "relationship",
                 (QM + "BlackScholesMerton",), "either"),

    # --- evidence / provenance questions ------------------------------
    EvalQuestion("ev-bsm", "Which paper introduced Black-Scholes?", "evidence",
                 (QM + "BlackScholesMerton_Evidence_BlackScholes1973", QM + "BlackScholesMerton"), "either"),
    EvalQuestion("ev-heston", "Who published the Heston model and where?", "evidence",
                 (QM + "HestonModel_Evidence_Heston1993", QM + "HestonModel"), "either"),
    EvalQuestion("ev-sabr", "What is the source for SABR?", "evidence",
                 (QM + "SABRModel_Evidence_HaganEtAl2002", QM + "SABRModel"), "either"),
    EvalQuestion("ev-mc-american", "What source backs the claim that Monte Carlo cannot do early exercise?",
                 "evidence", (QM + "MonteCarloOptionPricing_Evidence_LongstaffSchwartz2001",
                              QM + "MonteCarloOptionPricing_NoNativeEarlyExerciseLimitation"), "either"),
    EvalQuestion("ev-citation", "Give me the citation for the binomial tree model", "evidence",
                 (QM + "BinomialTreeModel_Evidence_CoxRossRubinstein1979", QM + "BinomialTreeModel"), "either"),

    # --- FIBO product / convention questions --------------------------
    EvalQuestion("fibo-swap", "Is a swap with one fixed leg and one floating leg a fixed-float interest rate swap?",
                 "product", (EX + "Swap1", FIBO_IRS + "FixedFloatInterestRateSwap"), "either",
                 "Must preserve the curated Asserted/Entailed/Reason explanation."),
    EvalQuestion("fibo-equity", "What exercise style does our Acme equity call option have?", "product",
                 (EX + "AcmeEquityCallOption", FIBO_SEC + "AmericanExerciseConvention"), "either",
                 "The cls-hv1 entailment; reason text must survive."),
    EvalQuestion("fibo-european", "What is a European exercise convention?", "product",
                 (FIBO_SEC + "EuropeanExerciseConvention",), "either"),
    EvalQuestion("fibo-basis", "Is a float-for-float basis swap a fixed-float swap?", "product",
                 (EX + "Swap2",), "either", "Negative control - must NOT be classified fixed-float."),
    EvalQuestion("fibo-policy", "Which pricing model goes with American exercise?", "product",
                 (POLICY + "BinomialTreeModel", FIBO_SEC + "AmericanExerciseConvention"), "either",
                 "Local teaching policy, must be labelled as such and not as a FIBO fact."),

    # --- definition / schema questions --------------------------------
    EvalQuestion("def-assumption", "What does the ontology mean by an assumption?", "definition",
                 (QM + "Assumption",), "either", "Schema partition, only reachable for definition queries."),
    EvalQuestion("def-reviewstatus", "What review statuses exist?", "definition",
                 (QM + "ReviewStatus",), "either"),

    # --- must return NOTHING canonical --------------------------------
    EvalQuestion("none-hjm", "HJM", "none", (), "none",
                 "Absent model. Semantic alone scores junk at 0.210; must not fabricate."),
    EvalQuestion("none-hjm-full", "What is the Heath-Jarrow-Morton framework?", "none", (), "none",
                 "High quant intent + both lookups miss => research suggestion is appropriate."),
    EvalQuestion("none-vasicek", "Does the graph document the Vasicek model?", "none", (), "none"),
    EvalQuestion("none-ticker", "AAPL", "none", (), "none",
                 "Low quant-model intent - must NOT be treated as a missing model."),
    EvalQuestion("none-typo", "blck schoels", "none", (), "none",
                 "Typo: near-miss on the alias table. Acceptable either to recover BSM or to "
                 "return nothing, but must never fabricate a new model."),
    EvalQuestion("none-unrelated", "What is the weather in London?", "none", (), "none",
                 "Must not trigger the governed research workflow."),

    # --- the approved_only guarantee for DRAFT models ------------------
    # These are the other half of resolve_visibility(): under the agent's
    # default visibility a NeedsReview model must yield a pointer and zero
    # draft content, however well it would score under developer_review.
    EvalQuestion("ptr-heston", "Heston", "none", (), "none",
                 "Draft model: pointer only, no canonical content.",
                 visibility="approved_only", expect_draft_pointer=True),
    EvalQuestion("ptr-sabr", "SABR", "none", (), "none",
                 "Draft model: pointer only.",
                 visibility="approved_only", expect_draft_pointer=True),
    EvalQuestion("ptr-binomial", "binomial tree model", "none", (), "none",
                 "Draft model: pointer only.",
                 visibility="approved_only", expect_draft_pointer=True),
    EvalQuestion("ptr-montecarlo", "Monte Carlo option pricing", "none", (), "none",
                 "Draft model: pointer only.",
                 visibility="approved_only", expect_draft_pointer=True),
)


# ---------------------------------------------------------------------
# Validation - run by `build`
# ---------------------------------------------------------------------

def validate_targets() -> tuple[list[str], list[str]]:
    """Confirms every target URI actually exists as a subject in one of the
    graphs. Returns (ok_ids, problems)."""
    import quant_model_graph as qmg
    import fibo_ontology
    from rdflib import URIRef

    known = set()
    for g in (qmg.combined_asserted(), fibo_ontology.asserted_graph()):
        known.update(str(s) for s in g.subjects())

    ok, problems = [], []
    seen_ids = set()
    for q in EVAL_SET:
        if q.id in seen_ids:
            problems.append(f"{q.id}: duplicate question id")
        seen_ids.add(q.id)
        if q.expected_class == "none" and q.targets:
            problems.append(f"{q.id}: expected_class 'none' must have no targets")
        if q.expected_class != "none" and not q.targets:
            problems.append(f"{q.id}: needs at least one target URI")
        missing = [t for t in q.targets if t not in known]
        if missing:
            problems.append(f"{q.id}: target(s) not present in any graph: {missing}")
        else:
            ok.append(q.id)
    return ok, problems


# ---------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------

@dataclass
class QuestionResult:
    id: str
    query: str
    channel: str
    expected_class: str
    got_class: Optional[str] = None
    hit_rank: Optional[int] = None     # 1-based rank of the first acceptable target; None = miss
    candidates: list[str] = field(default_factory=list)
    packet_tokens: Optional[int] = None
    elapsed_ms: float = 0.0
    draft_leak: bool = False
    draft_pointer: bool = False
    visibility: str = ""
    expect_draft_pointer: bool = False
    error: Optional[str] = None

    @property
    def hit_at_5(self) -> bool:
        return self.hit_rank is not None and self.hit_rank <= 5

    @property
    def ok(self) -> bool:
        """Whether this question passed, by its own definition of passing."""
        if self.error:
            return False
        if self.expect_draft_pointer:
            return self.draft_pointer and not self.draft_leak
        if self.expected_class == "none":
            return not self.candidates
        return self.hit_at_5


# A retriever is any callable taking (query) and returning a dict with at least
# {"candidates": [uri, ...], "query_class": str, "packet_tokens": int,
#  "draft_leak": bool}. context_retriever provides an adapter; keeping the
# harness structural like this is what lets shadow mode drive the OLD tools too.
Retriever = Callable[[str], dict]


def _draft_uris() -> set[str]:
    try:
        import context_index
        return {u for u, c in context_index.load_index().cards.items()
                if c.partition == "draft"}
    except Exception:
        return set()


def run_eval(retriever: Retriever, *, only_channels: Sequence[str] | None = None,
             k: int = 5) -> list[QuestionResult]:
    draft_uris = _draft_uris()
    results: list[QuestionResult] = []
    for q in EVAL_SET:
        if only_channels and q.channel not in only_channels:
            continue
        visibility = resolve_visibility(q, draft_uris)
        r = QuestionResult(id=q.id, query=q.query, channel=q.channel,
                           expected_class=q.expected_class, visibility=visibility,
                           expect_draft_pointer=q.expect_draft_pointer)
        t0 = time.perf_counter()
        try:
            out = retriever(q.query, visibility)
        except Exception as exc:  # a retriever crash is a result, not a stop
            r.error = f"{type(exc).__name__}: {exc}"
            r.elapsed_ms = (time.perf_counter() - t0) * 1000
            results.append(r)
            continue
        r.elapsed_ms = (time.perf_counter() - t0) * 1000
        r.candidates = list(out.get("candidates", []))[:20]
        r.got_class = out.get("query_class")
        r.packet_tokens = out.get("packet_tokens")
        r.draft_leak = bool(out.get("draft_leak", False))
        r.draft_pointer = bool(out.get("draft_pointer", False))
        for i, uri in enumerate(r.candidates, start=1):
            if uri in q.targets:
                r.hit_rank = i
                break
        results.append(r)
    return results


def score(results: Sequence[QuestionResult]) -> dict:
    """Turns raw results into the acceptance targets from the plan."""
    scored = [r for r in results if r.expected_class != "none"]
    nones = [r for r in results if r.expected_class == "none" and not r.expect_draft_pointer]
    pointers = [r for r in results if r.expect_draft_pointer]

    recall_at_5 = (sum(1 for r in scored if r.hit_at_5) / len(scored)) if scored else 0.0
    clean_none = (sum(1 for r in nones if not r.candidates) / len(nones)) if nones else 1.0
    toks = [r.packet_tokens for r in results if r.packet_tokens is not None]
    lat = sorted(r.elapsed_ms for r in results)

    def p95(xs):
        return xs[min(len(xs) - 1, int(round(0.95 * (len(xs) - 1))))] if xs else 0.0

    return {
        "questions": len(results),
        "passed": sum(1 for r in results if r.ok),
        "failed": sum(1 for r in results if not r.ok),
        "recall_at_5": round(recall_at_5, 4),
        "recall_at_5_target": 0.95,
        "abstain_rate_on_absent": round(clean_none, 4),
        "draft_leaks": sum(1 for r in results if r.draft_leak),
        "draft_pointer_ok": f"{sum(1 for r in pointers if r.ok)}/{len(pointers)}",
        "packet_tokens_p95": p95(sorted(toks)) if toks else None,
        "packet_tokens_max": max(toks) if toks else None,
        "latency_ms_p95": round(p95(lat), 1),
        "errors": sum(1 for r in results if r.error),
        "class_accuracy": round(
            sum(1 for r in results if r.got_class == r.expected_class) / len(results), 4
        ) if results else 0.0,
    }


def format_report(results: Sequence[QuestionResult], summary: dict) -> str:
    lines = [f"{'id':18s} {'vis':6s} {'rank':>5s} {'tok':>6s} {'ms':>7s}  class", "-" * 76]
    for r in results:
        rank = "MISS" if r.hit_rank is None else str(r.hit_rank)
        if r.expect_draft_pointer:
            rank = "PTR" if r.draft_pointer else "NOPTR"
        elif r.expected_class == "none":
            rank = "ok" if not r.candidates else f"LEAK({len(r.candidates)})"
        cls = f"{r.got_class or '-'}"
        if r.got_class != r.expected_class:
            cls += f" (want {r.expected_class})"
        tok = "-" if r.packet_tokens is None else str(r.packet_tokens)
        vis = "appr" if r.visibility == "approved_only" else "dev"
        flag = " " if r.ok else "!"
        lines.append(f"{flag}{r.id:17s} {vis:6s} {rank:>5s} {tok:>6s} {r.elapsed_ms:7.1f}  {cls}")
        if r.error:
            lines.append(f"    ERROR: {r.error}")
    lines.append("-" * 72)
    for key, val in summary.items():
        lines.append(f"  {key}: {val}")
    return "\n".join(lines)


def shadow(old: Retriever, new: Retriever) -> str:
    """Runs both retrievers over the whole set and reports per-question deltas -
    step 7 of the plan. The new path must win before the old tools are removed."""
    old_r = {r.id: r for r in run_eval(old)}
    new_r = {r.id: r for r in run_eval(new)}
    lines = [f"{'id':18s} {'old':>6s} {'new':>6s}  verdict", "-" * 60]
    better = worse = same = 0
    for q in EVAL_SET:
        o, n = old_r.get(q.id), new_r.get(q.id)
        if not o or not n:
            continue
        orank = o.hit_rank or 99
        nrank = n.hit_rank or 99
        if q.expected_class == "none":
            # Compare on whether the question actually PASSED, not on candidate
            # count. A draft-pointer question legitimately returns approved
            # candidates - "Heston" matches the approved
            # BlackScholesMerton_Evidence_Heston1993 citation - while still
            # correctly withholding draft content and emitting a pointer.
            verdict = "same" if o.ok == n.ok else ("BETTER" if n.ok else "WORSE")
        elif nrank < orank:
            verdict = "BETTER"
        elif nrank > orank:
            verdict = "WORSE"
        else:
            verdict = "same"
        better += verdict == "BETTER"
        worse += verdict == "WORSE"
        same += verdict == "same"
        lines.append(f"{q.id:18s} {orank if orank<99 else 'MISS':>6} {nrank if nrank<99 else 'MISS':>6}  {verdict}")
    lines.append("-" * 60)
    lines.append(f"  better={better}  worse={worse}  same={same}")
    lines.append(f"  old: {score(list(old_r.values()))}")
    lines.append(f"  new: {score(list(new_r.values()))}")
    return "\n".join(lines)


# ---------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("command", choices=["build", "list", "run", "shadow"])
    ap.add_argument("--channels", nargs="*", default=None,
                    help="restrict to lexical/semantic/either/none")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    if args.command == "build":
        ok, problems = validate_targets()
        print(f"{len(EVAL_SET)} questions; {len(ok)} with valid targets.")
        by_channel: dict[str, int] = {}
        by_class: dict[str, int] = {}
        for q in EVAL_SET:
            by_channel[q.channel] = by_channel.get(q.channel, 0) + 1
            by_class[q.expected_class] = by_class.get(q.expected_class, 0) + 1
        print("  by channel:", by_channel)
        print("  by class:  ", by_class)
        if problems:
            print("\nPROBLEMS:")
            for p in problems:
                print("  -", p)
            raise SystemExit(1)
        print("\nAll target URIs exist in the graphs.")

    elif args.command == "list":
        for q in EVAL_SET:
            print(f"{q.id:18s} [{q.channel:8s}] {q.expected_class:12s} {q.query}")

    elif args.command == "run":
        from context_retriever import eval_adapter
        results = run_eval(eval_adapter, only_channels=args.channels)
        summary = score(results)
        print(json.dumps({"summary": summary,
                          "results": [asdict(r) for r in results]}, indent=2)
              if args.json else format_report(results, summary))

    elif args.command == "shadow":
        from context_retriever import eval_adapter, legacy_eval_adapter
        print(shadow(legacy_eval_adapter, eval_adapter))


if __name__ == "__main__":
    main()
