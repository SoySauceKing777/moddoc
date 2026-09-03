# ModDoc Agent Pipeline — Technical Overview

This document describes what the ModDoc multi-agent pipeline currently
does, stage by stage, as implemented in this repository. It's intended as
a reference for writing a report on the system's architecture and
behavior.

## What ModDoc is

ModDoc takes a natural-language request about a financial product (e.g.
"Price a European call option on AAPL"), and runs it through a sequence
of specialized agents that together identify the product, select a
pricing model, gather supporting reference material, determine and
(where possible) autonomously fetch the numeric inputs the model needs,
compute a deterministic price and sensitivity analysis, and generate an
auditable documentation package — a Markdown narrative plus a
self-recalculating Excel workbook, backed by a structured audit trail.

Two entry points drive the same pipeline: a CLI (`app.py`) and a FastAPI
web UI (`webapp/`) that streams each stage's progress to the browser over
Server-Sent Events. Both call into the same orchestrator, `framework.py`.

## Design principles reflected in the pipeline

- **Deterministic where it matters, LLM where it doesn't.** Anything that
  must be numerically exact or reproducible every run (pricing, Greeks,
  sensitivity, the governance/audit sections of the documentation) is
  computed in plain Python/QuantLib, never left to the LLM. The LLM is
  used only for language tasks: classifying the product, choosing a
  model, listing inputs/assumptions, and writing the narrative sections
  of the documentation.
- **Human-in-the-loop checkpoint.** The pipeline always pauses after the
  numeric inputs are identified (and autofetched where possible) so a
  human reviews/overrides them before anything is priced. No run reaches
  pricing without that checkpoint.
- **Auditability.** Every agent appends a structured entry to
  `context.audit_trail` (successes, warnings, and errors alike), and the
  full context of a completed run is persisted to
  `audit_logs/audit_log.json`. The generated documentation itself
  includes governance sections (sign-off table, risk scorecard,
  independent benchmark, findings) that are assembled from this trail,
  not authored by the LLM.
- **Graceful degradation.** External/optional enrichment (Consensus
  academic search, live market data fetch) is never allowed to fail the
  run — a missing API key, an unresolvable ticker, or a network error
  just produces an audit-trail warning and the pipeline falls back to
  the next-best source (local corpus, manual input).

## Pipeline stages

The orchestrator (`framework.py`) runs the pipeline in two phases,
split by the human input checkpoint:

```
Phase 1 — run_until_inputs()
  1. Product Agent        (LLM)
  2. Retrieval Agent       (deterministic: local vectordb + Consensus API)
  3. Model Agent           (LLM)
  4. Input Agent           (LLM)
  5. Market Data Agent      (deterministic: live market data fetch)
       │
       ▼
  === PAUSE: status = "awaiting_input" — human reviews/edits input values ===
       │
       ▼
Phase 2 — resume_after_inputs()
  6. Assumption Agent      (LLM)
  7. Pricing Agent         (deterministic: QuantLib)
  8. Sensitivity Agent     (deterministic: QuantLib)
  9. Documentation Agent   (deterministic front/back matter + one LLM call)
 10. Audit Agent           (deterministic: persists the full run record)
```

Every stage receives and returns the same `WorkflowContext` object
(`context.py`), progressively filling in more fields as it passes through
the pipeline. This shared, append-only context is what lets the final
Documentation Agent and the Audit Agent see everything every prior stage
produced.

---

### 1. Product Agent (`agents/product_agent.py`)

**Type:** LLM call, via `BaseAgent.invoke()` → `llm.ask_claude()` (Claude
Agent SDK, model `claude-haiku-4-5`, `effort="low"` — small prompt, simple
classification, so a cheap model at low effort is sufficient).

**Input:** `context.user_query` — the raw natural-language request.

**What it does:** Prompts the LLM to classify the request into a
financial product and, where identifiable, its underlying asset (e.g.
`{"product": "European Put Option", "underlying": "Apple Inc (AAPL)"}`),
parsed via `utils/json_parser.extract_json` (which tolerates markdown code
fences and stray text around the JSON payload).

**Output:** `context.product`, `context.underlying`. Appends `{agent,
product}` to the audit trail.

---

### 2. Retrieval Agent (`agents/retrieval_agent.py`)

**Type:** Deterministic (no LLM call itself) — it retrieves context that
later LLM stages will consume.

**Input:** `context.product`.

**What it does, in two parts:**

1. **Local corpus retrieval.** Queries the persisted Chroma vector
   database (`rag/retriever.py`) for the 3 most similar chunks to
   `context.product`, using Ollama embeddings (`nomic-embed-text`, via
   `rag/ollama_embeddings.py` / `rag/chroma_embeddings.py`). The corpus
   itself is built offline by `rag/ingest.py`, which loads every PDF/TXT
   file in `docs/`, splits them into ~1000-character chunks (200-char
   overlap), embeds them, and persists them to `./vectordb`.
2. **Consensus academic search.** If `CONSENSUS_API_KEY` is configured,
   also queries the Consensus.app research API
   (`rag/consensus_client.py`, `GET api.consensus.app/v1/quick_search`)
   for peer-reviewed papers relevant to the product, restricted to
   papers with at least `CONSENSUS_CITATION_THRESHOLD` citations (default
   20) — both via the API's own `citation_min` parameter and a
   client-side re-check. This citation count acts as a confidence gate:
   a thinly-cited paper is treated as unproven and excluded, rather than
   added to context on the same footing as a well-corroborated one.

**Output:** `context.retrieved_context` (local chunks + formatted
Consensus summaries concatenated together) and `context.sources` — a
list of `{type: "local", source, page}` and/or `{type: "consensus",
source, citations, url}` entries used for citation in the final
documentation. Logs either `{consensus_citation_threshold,
consensus_sources_found}` or a `consensus_search_skipped` warning (no
API key) to the audit trail.

---

### 3. Model Agent (`agents/model_agent.py`)

**Type:** LLM call.

**Input:** `context.product`, `context.retrieved_context`.

**What it does:** Asks the LLM to select a pricing/valuation model using
*only* the retrieved context (returns `UNKNOWN` if the context doesn't
mention one) — this keeps model selection grounded in the retrieved
documentation rather than the LLM's general knowledge.

**Output:** `context.model`, `context.model_reason`.

---

### 4. Input Agent (`agents/input_agent.py`)

**Type:** LLM call, with deterministic normalization on top.

**Input:** `context.product`, `context.model`, `context.retrieved_context`.

**What it does:** Asks the LLM to enumerate the inputs the chosen model
needs (name, symbol, type, required, description), then
`normalize_inputs()` coerces the LLM's (sometimes inconsistent) output
into a canonical shape. For the vanilla Black-Scholes case specifically,
if the LLM's symbol set doesn't match the canonical set the pricing tool
actually expects (`S, K, T, sigma, r, q, option_type` —
`pricing/blackscholes.py`), it's discarded outright and replaced with the
canonical list, logging an `llm_inputs_overridden` warning. This
guarantees the web form and the deterministic pricing step always agree
on exactly which keys will be needed downstream.

**Output:** `context.inputs` (list of input specs).

---

### 5. Market Data Agent (`agents/market_data_agent.py`)

**Type:** Deterministic, no LLM call — autonomous live-data fetch.

**Input:** `context.underlying`, `context.inputs`.

**What it does:** Attempts to pre-fill whichever of the required numeric
inputs are market-observable, using live data via `yfinance`
(`market_data/fetch.py`):

| Symbol | Source | Method |
|---|---|---|
| `S` (spot) | Yahoo Finance live quote | `fast_info["last_price"]` |
| `q` (dividend yield) | Yahoo Finance dividend history | trailing-12-month dividend total ÷ current price |
| `sigma` (volatility) | Yahoo Finance price history | annualized std-dev of daily log returns, 90-trading-day lookback |
| `r` (risk-free rate) | `^IRX` (13-week T-bill) | latest close ÷ 100 |

A ticker is first extracted from `context.underlying` (regex on the
parenthesized symbol, e.g. `"Apple Inc (AAPL)"` → `AAPL`); if none can be
resolved, or any individual fetch fails (bad ticker, no network, not
enough history), that failure is caught **per field** and logged as an
`autofetch_failed`/`ticker_not_resolved` warning — it never aborts the
run. **Strike (`K`) and maturity (`T`) are deliberately never
autofetched**, since they're contract terms of the specific option being
valued, not market-observable quantities.

**Output:** `context.autofetched_inputs` (per-symbol value + source +
ticker, for provenance) and a pre-filled `context.input_values`. Critically,
this only *pre-fills* the values the human is about to review — it does
not bypass the human checkpoint below.

---

### === Human checkpoint ===

`context.status` is set to `"awaiting_input"` and phase 1 returns. The
web UI renders a form seeded with the autofetched defaults (each
autofetched field shows an "Autofetched: ..." provenance badge); the CLI
prints each value as a default the user can accept with Enter or
overwrite. Only once the human submits does `resume_after_inputs()` run,
with `context.input_values` set to exactly what was submitted (accepted
defaults and/or overrides alike).

---

### 6. Assumption Agent (`agents/assumptions_agent.py`)

**Type:** LLM call.

**Input:** `context.model`.

**What it does:** Asks the LLM to list the standard assumptions behind
the selected model (e.g. constant volatility, frictionless markets).

**Output:** `context.assumptions` (list of strings).

---

### 7. Pricing Agent (`agents/pricing_agent.py`)

**Type:** Deterministic, no LLM call.

**Input:** `context.model`, `context.input_values`.

**What it does:** If the identified model is a supported vanilla
Black-Scholes/European option (`pricing.blackscholes.is_vanilla_black_scholes`),
prices it via QuantLib's `AnalyticEuropeanEngine` over a
`BlackScholesMertonProcess` — a closed-form analytical solution, no
numerical approximation. Produces price and all five Greeks (delta,
gamma, vega, theta, rho). Unsupported models, or invalid/missing input
values, are caught and recorded as `pricing_supported = False` with a
`pricing_error`, rather than raising.

**Output:** `context.pricing_result`, `context.pricing_supported`,
`context.pricing_error`.

---

### 8. Sensitivity Agent (`agents/sensitivity_agent.py`)

**Type:** Deterministic, no LLM call. Skipped if pricing wasn't supported.

**Input:** `context.input_values`.

**What it does:** Re-prices the option across a range of spot prices
(±30% around the base case, 21 points) to build a price-vs-spot curve,
and re-prices it under ±5% volatility shocks to build a Greeks-under-stress
table — both via the same deterministic QuantLib engine used by the
Pricing Agent.

**Output:** `context.sensitivity` (`spot_curve`, `greeks_table`).

---

### 9. Documentation Agent (`agents/documentation_agent.py`)

**Type:** Hybrid — deterministic front/back matter, plus exactly one LLM
call for the narrative middle section.

**Input:** essentially the entire context built up by every prior stage.

**What it does:** Assembles the final documentation as three concatenated
parts:

1. **Deterministic front matter** (never LLM-authored, so it's identical
   every run given the same inputs): a governance/validation status
   block, a sign-off table, a model risk scorecard (rates data &
   calibration based on how many inputs were actually autofetched this
   run, and independent-benchmark agreement), a notation table, and the
   parameter calibration methodology reference (now describing the
   Market Data Agent's autofetch behavior per symbol).
2. **One LLM call** — a single large prompt embedding the user query,
   product, model, inputs, submitted input values, assumptions, the
   deterministic pricing/sensitivity results, the retrieved context
   (local + Consensus, formatted with citation counts), and the source
   list — asking for Product Overview, Model Selection Rationale,
   Required Inputs, Assumptions, Expected Outputs, Limitations &
   Weaknesses, and References. The prompt explicitly instructs the LLM
   to prefer citing better-corroborated (higher-citation-count) Consensus
   sources when several sources support the same point, and to present
   the deterministically computed price/Greeks/sensitivity numbers
   as-is rather than recomputing them.
3. **Deterministic appendix**: an independent-benchmark table
   cross-checking QuantLib's price/Greeks against a from-scratch, pure-Python
   closed-form Black-Scholes-Merton implementation
   (`pricing/closed_form.py`) — with an automatic explanatory note when
   the two disagree by more than floating-point noise (typically a
   date/day-count convention difference, not a computational error) — a
   step-by-step calculation walkthrough, and a findings table pulled
   from every warning/error any prior agent logged to the audit trail.

**Output:** `context.documentation` (the full Markdown document).

---

### 10. Audit Agent (`agents/audit_agent.py`)

**Type:** Deterministic, no LLM call.

**Input:** the complete final `context`.

**What it does:** `build_audit_record()` serializes essentially every
field of the context (query, product, model, inputs/values, assumptions,
retrieved context and sources, pricing and sensitivity results,
documentation, status, errors, and the full per-agent audit trail) into
one record, timestamps it, and appends it as one line of JSON to
`audit_logs/audit_log.json`. Writes are lock-protected since the web
layer can run concurrent runs against the same file.

---

## Supporting subsystems

- **`llm.py`** — the single point where every LLM-calling agent talks to
  the model. `ask_claude()`/`ask_claude_with_tools()` (Claude Agent SDK,
  `tools=[]` so the CLI's default built-in toolset isn't paid for on a
  pure prompt-in/text-out call) drive every text-generating agent
  (Product, Model, Input, Assumption, Documentation), each right-sized
  per agent via `model`/`effort`/`max_budget_usd` — see each agent's
  `__init__`. `ask_llm()` (an HTTP POST to a local Ollama server) is kept
  but no longer used by any agent's default path.
- **`utils/json_parser.py`** — tolerant JSON extraction from LLM
  responses (strips markdown fences, recovers the first well-formed JSON
  object from surrounding text).
- **`rag/`** — the local retrieval-augmented-generation subsystem
  (ingestion, embeddings, retriever) plus the newer Consensus API client.
- **`market_data/`** — the autonomous live-data fetch subsystem used by
  the Market Data Agent.
- **`context.py`** — the single `WorkflowContext` dataclass threaded
  through every stage; it's also what gets serialized (via
  `dataclasses.asdict`) for the web UI's SSE events, the `/api/runs/{id}`
  endpoint, the audit log, and the Excel export.
- **`webapp/run_manager.py`** — drives the same pipeline in a background
  thread per run and streams `stage_start`/`stage_complete`/
  `awaiting_input`/`run_complete`/`run_error` events to the browser over
  SSE, trimming each event's payload down to just the fields that stage
  populates.
- **`excel_export.py`** — builds a self-recalculating `.xlsx` (Pricing,
  Sensitivity, Documentation, Audit Trail sheets) with live Excel
  formulas from the same final context, so the CLI and web UI produce an
  identical workbook.

## Current scope and limitations

Worth noting explicitly for a report on the system's maturity:

- Only vanilla European (Black-Scholes-Merton) options are supported by
  the deterministic pricing engine; other identified models fall through
  to `pricing_supported = False`.
- Every text-generating stage (Product, Model, Input, Assumption,
  Documentation) depends on Claude via the Claude Agent SDK — there is no
  local/offline fallback for language generation. Ollama remains a
  dependency only for embeddings (`rag/ollama_embeddings.py`, used by
  Retrieval Agent's vector search).
- Consensus enrichment and market-data autofetch are both optional,
  best-effort additions; either can be absent without breaking a run, but
  the pipeline as a whole is not usable fully offline given the Claude
  dependency above.
- The risk-free rate is a short-term T-bill proxy (`^IRX`), not a full
  maturity-matched yield curve; volatility is historical/realized, not
  implied from listed option prices — both are noted as such in the
  generated documentation's calibration methodology section.
- This is explicitly framed (in the documentation it generates) as a
  feasibility demonstration, not a formally validated model — it has not
  undergone independent model risk review, SR 11-7-equivalent validation,
  or backtesting against observed market prices.
