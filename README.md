# ModDoc

Two small, honestly-scoped knowledge graphs plus a Claude Agent SDK retrieval agent that queries both:

1. **A trimmed FIBO teaching profile** (`fibo_ontology.ttl` / `fibo_ontology.py`) - real Financial Industry
   Business Ontology classes and axioms (interest rate swaps, option exercise conventions), reasoned over
   with real OWL-RL entailment. Explicitly a teaching excerpt, not a production canonical graph - see that
   file's header for exact provenance and what was deliberately left out.
2. **A quant-model metadata ontology** (`quant_model_ontology.ttl` / `quant_model_drafts.ttl`) - a
   **project-specific vocabulary, not an industry standard**, describing pricing/risk models themselves:
   their equations, assumptions, inputs/outputs, calibration parameters, known limitations, authoritative
   sources, and Python implementation links. It cross-references FIBO's classes but is a deliberately
   separate graph - see `quant_model_ontology.ttl`'s header for the full boundary explanation.

An interactive course, `fibo_course.html`, walks through how both graphs and the agent work; open it in a
browser (no server needed for the course itself).

## Why two graphs, not one

FIBO is a financial-domain vocabulary - instruments, conventions, legal/contractual structure. It has no
notion of a stochastic differential equation, a calibration parameter, or a citation to a 1973 economics
paper, and it shouldn't grow one. The quant-model ontology is the opposite: it knows nothing about
settlement conventions or legal entities, only about the models used to price and risk-manage instruments.
Keeping them separate means neither vocabulary has to compromise its own domain, and it means a claim can
always be traced to exactly one side of the boundary - see `fibo_course.html`'s Lesson 5.

**Numerical pricing is out of scope for the current retrieval agent.** The implementation remains isolated
in Python (`quant_model_impl/`) for a future phase. Neither graph, and no OWL-RL reasoning pass over either
of them, computes a price - reasoning here only derives *classifications*
(e.g. "this model is a `EuropeanOptionPricingModel`") from asserted structural facts.

## Repository layout

| Path | What it is |
|---|---|
| `fibo_ontology.ttl` / `fibo_ontology.py` | Trimmed FIBO teaching profile + OWL-RL reasoning helpers |
| `quant_model_ontology.ttl` | Vocabulary + **approved** model metadata (currently: Black-Scholes-Merton only) |
| `quant_model_ontology_header.ttl` | The hand-authored provenance/disclaimer header always prepended to the file above (see "Why a separate header file" below) |
| `quant_model_drafts.ttl` / `quant_model_drafts_header.ttl` | Agent-drafted, **not yet approved** model metadata (including BGM/LIBOR market-model research) |
| `quant_model_shapes.ttl` | SHACL shapes checked before any model may be promoted |
| `quant_model_sources/*.json` | Structured, cited evidence records - one per model, hand-reviewed |
| `quant_model_sources/research_log.jsonl` | Append-only audit log: every draft/research/promotion event |
| `quant_model_graph.py` | RDFLib loading, SHACL + provenance validation, OWL-RL closure, promotion, query/describe helpers |
| `quant_model_agent.py` | Deterministic evidence-to-Turtle drafting, the background-research trigger, CLI |
| `research_pipeline.py` | Typed source admission, field normalization, explicit outcomes, and deterministic evidence-to-JSON compilation |
| `quant_model_impl/black_scholes.py` | The one place in this repo that computes an option price |
| `quant_model_view.html` / `quant_model_view.json` | Developer graph viewer + its exported data |
| `retrieval_agent.py` | The context-only Claude agent - progressive retrieval + governed research |
| `quant_model_refiner.py` | Offline graph audit + targeted Scholar Gateway/WebSearch repair of draft gaps |
| `context_index.py` | Trust-boundary partitions, node cards, lexical + optional vector index, version manifest |
| `context_retriever.py` | Runtime: classify -> hybrid search -> RRF -> one-hop -> rank -> pack |
| `context_budget.py` / `context_metrics.py` | Budget limits and charging; retrieval observability |
| `context_vocabulary.py` | Hand-maintained aliases, acronyms and predicate glosses |
| `context_eval.py` | 53 labelled retrieval questions + the measurement/shadow harness |
| `fibo_course.html` | Interactive course covering both graphs and the agent |
| `tests/` | Unit + validation tests (pytest) |

### Governed live-research architecture

Live agents are evidence collectors only. Five bounded specialists retrieve claims and complete source
records; they never generate Turtle and no LLM is used to merge the final JSON. `research_pipeline.py`
rejects malformed or non-peer-reviewed sources together with dependent claims, deduplicates papers by DOI
or canonical URL, preserves at least one source per covered field, and compiles the admitted claims into the
downstream JSON contract deterministically. If a core field is missing, `research_model_field()` performs
one narrow, typed recovery call for that field. Failures return an explicit status (`temporarily_unavailable`,
`insufficient_evidence`, or `validation_failed`) instead of being collapsed into "not documented."

Draft validation permits explicitly recorded `qf:fieldNotDetermined` gaps; promotion validation does not.
The outer retrieval process prints the governed research tool result verbatim and suppresses an additional
model-written restatement, preventing unsupported facts from being added after validation.

### Separate graph-refinement architecture

`quant_model_refiner.py` is an explicit maintenance process and is never called by the user-facing
retrieval pipeline. Its audit is deterministic and token-free. It scans both trust partitions for
declared `qf:fieldNotDetermined` values, silent empty fields, contradictory “empty” fields whose existing
evidence discusses the missing subject, stale gap markers, and `not applicable` conflicts. Approved
records are report-only; only drafts can be changed.

For each writable finding, the refiner persists a `qf:fieldNotDetermined` marker first, then runs one
field-specific collector. The collector uses Wiley Scholar Gateway first and authoritative WebSearch as
the fallback; Consensus is not exposed to this process. A separate verifier checks the proposed value
against its cited source. Code—not an LLM—then maps the verified JSON value to RDF and reruns SHACL plus
provenance validation. Unsupported, malformed, unavailable, or validation-breaking candidates leave the
gap marker in place. Successful collector and verifier responses are cached, and `QM_REFINER_MAX_FIELDS`
(default 8) bounds the number of field jobs in one run.

The CLI prints each audit, collection, and verification stage immediately. One agent call has a 90-second
watchdog by default (`QM_REFINER_TIMEOUT` overrides it). A budget or turn-limit failure ends that field as
unresolved instead of restarting the same query through other specialist roles.

Audit without spending tokens or changing the graph:

```powershell
python quant_model_refiner.py audit --scope all
python quant_model_refiner.py audit "Wishart Multi-Factor Stochastic Volatility Model" --scope drafts
python quant_model_refiner.py refine "Wishart Multi-Factor Stochastic Volatility Model" --dry-run
python quant_model_refiner.py refine "Wishart Multi-Factor Stochastic Volatility Model" --max-fields 1
```

Scholar Gateway is a remote OAuth MCP connector. Authenticate it once under the same server key the
refiner uses:

```powershell
claude mcp add --transport http --scope user scholar_gateway https://connector.scholargateway.ai/mcp
claude mcp login scholar_gateway
```

If `claude` is not on `PATH`, use the SDK-bundled executable at
`.venv/Lib/site-packages/claude_agent_sdk/_bundled/claude.exe`. Scholar Gateway currently searches the
Wiley corpus rather than the whole finance literature, so a Scholar miss always falls through to
journal/publisher/DOI-focused WebSearch and is never interpreted as proof that a field is absent.

### Why a separate header file

`quant_model_graph.py`'s `promote()` loads `quant_model_ontology.ttl` with RDFLib, adds the newly-approved
model's triples, and re-serializes the whole graph. RDFLib's Turtle serializer does not preserve source
comments across a parse-modify-serialize round trip, so the provenance/disclaimer header living directly in
that file would be silently deleted on every promotion. It's kept in `quant_model_ontology_header.ttl`
instead and always prepended verbatim - edit that file for documentation changes; never hand-edit triples
below the `@prefix` block in `quant_model_ontology.ttl` itself, since the next promotion will overwrite them
from the in-memory graph.

## Setup

```
python -m venv .venv
.venv\Scripts\activate          # Windows
pip install -r requirements.txt
```

Requires the Claude Agent SDK to be authenticated on this machine (the same login Claude Code itself uses)
only for `retrieval_agent.py` and `quant_model_agent.py`'s live `research` command - every other command
below runs fully offline.

## Commands

**Generate a draft** from a reviewed evidence file in `quant_model_sources/`:
```
python quant_model_agent.py draft heston
```
Builds Turtle deterministically from `quant_model_sources/heston.json`, runs SHACL + provenance validation,
and appends it to `quant_model_drafts.ttl` as `qf:NeedsReview` (if it passed) or `qf:Draft` (if it didn't -
the issues are logged either way).

**Validate a draft** without writing anything:
```
python quant_model_agent.py validate heston
```

**Approve a draft** (moves it from `quant_model_drafts.ttl` into `quant_model_ontology.ttl`, re-checking
SHACL + provenance from scratch first - a stale prior validation is never trusted):
```
python quant_model_agent.py approve "Heston" --approver "your name"
```

**Rebuild the inferred graph** (re-runs OWL-RL closure and reports the asserted/inferred partition):
```
python quant_model_graph.py check
```

**Regenerate the developer viewer's data** (also re-runs live SHACL/provenance validation per model):
```
python quant_model_graph.py export
```

**Open the graph viewer** (must be served over HTTP - browsers block `fetch()` of local JSON from a
`file://` URL):
```
python -m http.server
```
then open `http://localhost:8000/quant_model_view.html`. It shows every model (approved and draft,
labeled), plus an interactive **Graph** tab with a full model landscape and a detailed per-model
neighborhood. The graph can filter relationship types, focus a model, inspect nodes, pan/zoom, and open
the selected model's full record. The viewer also shows asserted vs. OWL-RL-inferred types,
inputs/outputs/assumptions/equations with their sources
grouped by declared source role, calibration parameters, implementation status, FIBO cross-references,
any declared research gaps (a field the research never established is shown as `not determined`, never as
a blank or a false-looking default), live validation results, the research log, and a form for
drafting a new model's evidence JSON by hand (it cannot write files itself - it builds the JSON for you to
save and run through the same CLI pipeline as any other draft).

**Run the retrieval agent**:
```
python retrieval_agent.py "What assumptions does Black-Scholes-Merton make, and does it support American early exercise?"
python retrieval_agent.py "What is the Heston model and how does it relate to Black-Scholes?"
```
or with no argument, interactively. The agent retrieves progressively: `retrieve_context` first, then
`expand_node` on a URI the packet printed, then `get_evidence` for a citation, and `research_quant_model`
only when there is no canonical context. See `retrieval_agent.py`'s module docstring for the full routing
logic and the five context answer labels (FIBO fact / Quant-model metadata / Source-backed claim / OWL-RL
entailment / Local teaching policy) every answer is expected to use.

## Context retrieval and budgeting

The agent no longer pastes whole pre-formatted blocks into its prompt. It retrieves
*progressively* from a hybrid index over both graphs, under a token budget.

```
python context_index.py fetch-model   # optional; installs the embedding model + checksum lock
python context_index.py build         # ~6s first time; second run reports {"outcome": "noop_files"}
python context_index.py status        # index version, card counts, staleness
python context_eval.py run            # measure retrieval against 53 labelled questions
python context_eval.py shadow         # compare the new path against the old tools
```

**How it works.** `context_index.py` parses the graphs, runs SHACL, runs OWL-RL **once per trust
boundary**, materializes asserted and inferred triples separately into `.context_cache/triples/*.nt`,
and builds one prose "node card" per URI. Card text — never Turtle — is what gets embedded; the RDF
URI is the vector record's id. At query time `context_retriever.py` classifies the query, searches
lexically and semantically, fuses with reciprocal-rank fusion, expands **one hop** over an allow-listed
set of predicates, ranks, and packs facts until the budget is spent. OWL-RL never runs at query time.
A packet carries each node's `skos:definition` alongside its relationships, so an answer can say what a
model and each of its assumptions, inputs and outputs *mean* rather than only what they connect to.

**Three guarantees, and how each is enforced:**

| Guarantee | Mechanism |
|---|---|
| Drafts never reach canonical context | `visibility="approved_only"` is the default and no agent tool can change it. The draft partition is opened only to emit a *pointer*. Measured motivation: on a merged closure, `HestonModel qf:generalizes BlackScholesMerton` — a **draft** assertion — would make an approved Black-Scholes packet claim it is "generalized by Heston". Separate closures make that unreachable, not merely down-ranked. |
| The token ceiling is never exceeded | Enforced in **characters**, not tokens. There is no Claude tokenizer offline, so a token-based ceiling would rest on an estimate; `len(text) <= max_chars_for(max_tokens)` is a property of the emitted string. `CHARS_PER_TOKEN = 3.0` against a measured 3.92 buys ~30% headroom, and LaTeX (measured 1.94 chars/token) is capped in cards for the same reason. |
| No RDF syntax reaches a prompt | `format_packet()` is the only producer of packet text and renders from `ContextFact` fields plus a predicate gloss. Every URI sits in a labelled `uri=` / `evidence=` / `url=` field. |
| A closed set is answered whole or not at all | A model's assumptions, inputs, outputs, equations, limitations and calibration parameters each share a *completion group*. `GroundingLedger.expanded_ids()` expands any selection to every emitted member, to a fixed point. Measured motivation: a live run retrieved all six Black-Scholes-Merton assumptions and answered with five, which reads as the whole list and is simply false. Distinct from an atomic bundle, which binds facts for the *budget*; this binds them for *selection*. |
| Enrichment never displaces a fact | Definitions and unit notes are marked `detail` and ranked into a band strictly below every load-bearing fact, so the budget always sheds explanation before substance. Scored naively they outranked the model's own family, inputs and equations and pushed them out of the packet entirely. |

**Semantic search is optional.** With no model installed the index is lexical-only and still meets the
acronym, draft-exclusion, budget and traversal targets — acronyms are a *lexical* guarantee by design,
since measured cosine puts "BSM" nearest `BinomialTreeModel` (0.271) with the right model only 4th.
Embeddings earn their place on paraphrase, where they score 0.55–0.65 on queries sharing no label text.

**Measured results** (`python context_eval.py run`, 53 labelled questions):

| Target | Threshold | Actual |
|---|---|---|
| Target-node Recall@5 | ≥ 95% | **100%** |
| Draft leakage | 0 | **0** |
| Draft pointers emitted | 4/4 | **4/4** |
| Abstention on absent models | — | **100%** |
| Default packet p95 | ≤ 7,000 tok | **6,217** |
| Hard-budget breaches | 0 | **0** |
| Warm retrieval p95 | ≤ 1 s | **21.2 ms** |

Shadow mode (`python context_eval.py shadow`) is what justified replacing the old tools: the previous
`query_fibo_ontology` + `query_quant_model` path scored recall@5 **0.23** with 16/53 passing and a 254 ms
p95, versus **1.00** / 53 of 53 / 14.5 ms for the new path — and 0/4 draft pointers versus 4/4.

**Observability.** Every retrieval appends a row to `context_metrics.jsonl`, and each agent run prints
a usage line plus the run's *exact* token usage from `ResultMessage.usage`:

```
[context] retrieve_context q=model cand=8/33 seeds=2 hops=1 facts=35/35 ctx=1,915/2,000 tok (96%) drafts=1 trunc=token_budget 3037ms
[run tokens] in=6 out=1,401 cache_read=10,268 tools=2 turns=3 cost=$0.0462
```

The **Context Budget** tab in `quant_model_view.html` shows the same data: index status and staleness,
the budget profiles, and recent retrievals with utilization bars.

The final live approved-record regression for Black-Scholes-Merton uses one context retrieval plus one
three-source evidence batch: **2 tools / 3 turns / 2,182 output tokens / 21,174 cache-read tokens /
$0.0871**. The failing baseline used 8 tools / 9 turns / 3,521 output tokens / 32,759 cache-read tokens /
$0.1071, including a zero-result predicate expansion and a duplicate evidence fetch.

*Not in scope:* live in-run context usage (`get_context_usage()`) needs a stateful `ClaudeSDKClient`
instead of the one-shot `query()` helper, which would change the agent's control flow — and that loop is
what Lesson 1 of the course teaches. Run-level `ResultMessage.usage` is used instead.

## The approval gate

A model may not become `qf:Approved` unless, at the moment `approve` is run:
- It has at least one authoritative `qf:hasSource`.
- At least one `qf:hasInput` and one `qf:hasOutput` are present.
- At least one `qf:hasAssumption` is stated explicitly.
- At least one `qf:hasEquation` is present, or the model/equation is marked `qf:qualitativeOnly`.
- Its `qf:implementedBy` link is either a real, importable Python callable, or explicitly
  `qf:ImplementationUnavailable` - never silently missing.
- SHACL validation (`quant_model_shapes.ttl`) conforms.
- A developer runs `approve` - this is a procedural check (who is allowed to run the command), not
  something a graph library can verify on its own.

## About the one demo approval already in this repository

Black-Scholes-Merton is the only currently-`qf:Approved` model. It was promoted as the last step of
building this feature, to demonstrate the complete vertical slice end to end (source evidence -> draft
Turtle -> validation -> approval -> OWL-RL graph -> developer view -> retrieval-agent query) per the
project's own request - see its `qf:approvedBy` literal in `quant_model_ontology.ttl`. In normal use,
`approve` is a deliberate action a developer takes after reviewing a model in `quant_model_view.html`, not
something run automatically. The binomial tree, Heston, SABR, and Monte Carlo option-pricing method are
intentionally left as `qf:NeedsReview` drafts - well-sourced (see their evidence files and the citations
below), but not promoted, so the review gate has something real to demonstrate.

## Sources cited by the initial five models

- Black, F. and Scholes, M. (1973). "The Pricing of Options and Corporate Liabilities." *Journal of
  Political Economy* 81(3), 637-654.
- Merton, R. C. (1973). "Theory of Rational Option Pricing." *Bell Journal of Economics and Management
  Science* 4(1), 141-183.
- Cox, J. C., Ross, S. A., and Rubinstein, M. (1979). "Option Pricing: A Simplified Approach." *Journal of
  Financial Economics* 7(3), 229-263.
- Heston, S. L. (1993). "A Closed-Form Solution for Options with Stochastic Volatility with Applications to
  Bond and Currency Options." *Review of Financial Studies* 6(2), 327-343.
- Hagan, P. S., Kumar, D., Lesniewski, A. S., and Woodward, D. E. (2002). "Managing Smile Risk." *Wilmott
  Magazine*, 84-108.
- Boyle, P. P. (1977). "Options: A Monte Carlo Approach." *Journal of Financial Economics* 4(3), 323-338.
- Longstaff, F. A. and Schwartz, E. S. (2001). "Valuing American Options by Simulation: A Simple
  Least-Squares Approach." *Review of Financial Studies* 14(1), 113-147. (Cited only for the
  early-exercise-via-simulation limitation on the Monte Carlo record - it is a distinct extension, not part
  of the base method drafted here.)

## Tests

```
python -m pytest tests/ -v
```

238 tests covering: Turtle parsing, SHACL validation (both passing and deliberately-broken cases), the
asserted/inferred OWL-RL partition, model classification (including negative controls - Black-Scholes-
Merton must NOT be entailed a stochastic-volatility model, Monte Carlo must NOT be entailed an
American-option model), source provenance, draft promotion rules (success and rejection, isolated via a
temporary graph so the suite never mutates this repository's real `.ttl` files), the guardrail against an
unqualified early-exercise claim, scope-versus-evidence coverage (a fact qualified with `qf:validUnder`
must rest on a source whose `qf:establishesScope` reaches that scope — the check that caught a
dividend-adjusted Black-Scholes PDE cited only to the zero-dividend 1973 paper), self-contained
subgraph extraction (a model's record must validate the same way whether checked as part of the
drafts graph or pulled out on its own for promotion), claim-text merging that drops a paraphrase
of a claim the same source already states, qf:PricingModel being earned from a record's own outputs
rather than defaulted onto every draft, the separation of a field that is inapplicable to a kind of
model from one the research merely failed to establish (without it the shapes demanded an
option-exercise convention from every model, so no non-option model could ever be approved),
valuation being its own kind of model rather than being squeezed into pricing or
statistical (`qf:ValuationModel`, classified from a record's own outputs), academic books and
chapters being admissible evidence under their own
`qf:AcademicBook` type, with the citation's own bibliographic shape deciding that type so a chapter
cannot enter as a journal article, a fresh draft closing its own declared gaps through one
targeted specialist per owning role (set `QM_AUTO_ENRICH=0` to skip it), a reviewer being able to
record WHAT they resolved rather than only that they did, the evidence gate on both exercise fields, and the four
retrieval-agent tool handlers (called directly, without a
live model run - see `tests/test_quant_models.py`'s module docstring for why *tool routing itself* - which
tool Claude picks for a given free-text question - is a live-model decision outside a unit test's reach).

`tests/test_context_retrieval.py` covers the retrieval layer: acronym retrieval on the
lexical path alone, draft exclusion (including the specific `generalizes` leak), hop discipline, the
character-enforced ceiling across five budgets, asserted-versus-entailed labelling, the research gate, and
that an unchanged graph rebuilds nothing (asserted by counting embedder calls, not by trusting a flag).
They run offline with a stub embedder; `python -m pytest -m embeddings` runs the paraphrase suite against
real vectors and is the CI gate for semantic quality, since a skipped test proves nothing.

**Environment note:** `pyshacl` is included in `requirements.txt`. The live evidence-collection path in
`quant_model_agent.py` needs network access and Claude Agent SDK authentication. Tests inject ordinary
Python evidence packets, so source admission, compilation, typed failure handling, graph construction, and
the draft/approval boundary are all exercised without spending on a live model run.
