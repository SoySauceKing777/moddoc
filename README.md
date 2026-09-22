# ModDoc — independent model validation, from an unlabelled workbook to the report

A developer hands the framework a spreadsheet. It says nothing about which model it is;
it is formulas and cells. ModDoc reads it, decides which registered model it is, reuses
the **model card** that defines that model, prices the same trade independently with
QuantLib, compares both against the historical Murex valuation, and writes the result up
in the structure of the original validation report.

```
Unlabelled .xlsx -> identify -> reuse/enrich card -> resolve input mappings
  -> execute workbook and QuantLib -> compare with Murex -> source-matched report
```

Everything it cannot establish it says it cannot establish. That is the whole design.

```
python workbench_server.py                             # http://127.0.0.1:8765/quant_model_view.html
python model_research.py research "Heston model"       # build a card from the live web
python benchmark_extract.py --pdf-dir path\to\reports  # import historical Murex cases
python validation_database.py extract --pdf-dir path\to\reports --database output\murex_validation.sqlite
```

## The model card

The card is the shared definition of a model. AI populates it, and the same card then
drives identification, input mapping, pricing-adapter selection, report enrichment and
graph traversal. Fifteen canonical fields, defined once in `model_schema.py`; the AI
instructions, the validator, the editing forms and the RDF mapping are all generated from
that one definition.

| | |
|---|---|
| `label`, `definition` | what the model is, and what separates it from its family |
| `instruments`, `applicability` | what it is applied to, and the boundaries of use |
| `equations` | the governing mathematics, as LaTeX from a page that showed the formula |
| `methodology` | the ordered calculation steps, each referencing its inputs and outputs |
| `inputs`, `outputs` | identifiers, types, shapes, units, roles, sign and quotation |
| `conventions` | date, calendar, day-count, compounding, settlement, curve |
| `calibration_parameters`, `calibration_methodology` | what is fitted, and how |
| `assumptions`, `limitations` | what must hold, and where it breaks |
| `validation_specification` | comparable measures, benchmark data, invariants |
| `sources` | where a reviewer goes to check |

Every field carries an explicit **disposition** — complete, partial, not determined or not
applicable — and anything short of complete carries a reason. Silence is the one state the
validator refuses.

**A draft is allowed to be incomplete. It is not allowed to look complete.**

Cards are versioned. A card has a stable `card_id` that renaming does not change, and an
edit creates a revision rather than overwriting one. Every report and pricing run freezes
the exact revision it used, so later knowledge changes cannot rewrite a report already
issued.

Actual market values, workbook cells, prices, run findings and organisational approvals
stay **outside** the card. It is reusable knowledge, not a record of one submission.

## Why it is a graph and not a folder of records

Per-model children belong to their model: `qf:HestonModel_Cp_MeanReversionSpeed` carries
Heston's own definition of kappa and Heston's own evidence for it.

Two kinds of node are **shared**, and they are what traversal runs on:

```
qf:Instrument_EquityOption      <- every model that prices equity options points here
qf:Concept_MeanReversionSpeed   <- every model with that parameter points here
```

So *"which models price swaptions"*, *"which models share this parameter"* and *"which
models share this calculation step"* are single hops. The vocabulary grows on its own as
research runs — nothing is pre-declared.

```
python model_retrieval.py neighbors "Heston model"
```

## The submission workflow

### Identification and binding

A `.xlsx` is inspected for its formulas, dependencies, labelled inputs and output cells,
and matched against the registered adapters. It proceeds automatically only when that
evidence is unambiguous; two cells both labelled *spot price* is a question for a reviewer,
not a coin toss. Macros, embedded objects, external links and volatile functions such as
`TODAY()` are refused outright — a workbook that reprices itself against the clock cannot
reproduce a historical valuation date.

The binding that comes out of this freezes the card revision, the workbook hash, the cell
mappings, the unit scales, the adapter and the calculation conventions.

### Pricing

QuantLib, pinned to the tested **1.43**, in an isolated worker. Registered adapters:

| Adapter | Product |
|---|---|
| `black_scholes_merton` | European Black-Scholes-Merton |
| `garman_kohlhagen` | FX options, expiry distinct from delivery |
| `black_forward` | Forward Black on supported European vanillas |
| `fixed_float_irs` | Fixed/floating IRS, explicit discount and projection curves |
| `term_basis_swap` | Supported term-index floating/floating swaps |

Caps and floors, swaptions, averaged-prime swaps and non-deliverable swaps are explicitly
**unsupported** in this release. A product that is not in this table cannot be priced
through a neighbouring one.

Exact valuation dates, schedules, fixings, curve data and conventions are required. Today's
date, generic curve assumptions and fabricated market data are never substituted for them.

The workbook is recalculated through Excel on a fresh disposable copy per case. When that
fails, the run says so — the value Excel last saved is never used as a fallback, because a
cached number is indistinguishable from a computed one.

### Comparison

Four output origins are kept distinct: historical Murex, the historical independent
validator's figure from the PDF, the newly calculated QuantLib figure, and the newly
recalculated workbook figure. The primary accuracy comparison is **QuantLib versus Murex**
on the same documented inputs; workbook-versus-QuantLib and workbook-versus-Murex are
shown where eligible.

Currency, unit, quotation basis and sign convention must align before any two numbers are
compared. Relative difference is **undefined** against a zero reference, not infinite.
Without an approved tolerance policy a difference is reported as **unassessed** — never as
passed.

Economic P&L and risk sensitivities are separate validation categories. Neither stands in
for a base-valuation comparison.

## The reports

Two templates, matching the headings, numbering, tables, typography and front matter of
their source reports, exported as Letter-sized PDFs from the same HTML the browser
previews.

```
Executive Summary; 1 Background and Introduction; 2 Portfolio Overview;
3 Model Implementation and Usage; 4 Model Version Control; 5 Governance;
6 Model Overview; 7 Inputs to the Model; 8 Types of validations performed;
9 Model Weakness; 10 Findings; 11 Recommendations; 12 On-going Monitoring; Appendix A
```

Black-Scholes groups its validations by test type; Cash Flow Discount groups them by
product and numbers every product whether or not this submission covered it, so section
8.8 is still Interest Rate Swaps. Tables are numbered in reading order and the index of
tables is derived from the same pass, so the two cannot disagree. The contents page is
resolved against the rendered PDF.

Card methodology, equations and assumptions map into Model Overview; inputs and conventions
into Inputs; the pricing run into Validations. Governance, committee sign-off, risk scores
and organisational facts are **marked placeholders** — historical approvals and findings
from the source PDF are never reused as current facts. There is no "Model Card" section:
the card feeds the source sections rather than adding one.

## The research pipeline

```
research_model("Derman-Kani implied binomial tree")
  |
  +-- 1. GRAPH CHECK ......... no LLM, no network
  |        A complete card returns here. Zero agents, zero cost.
  |
  +-- 2. COORDINATOR AGENT ... identity ONLY
  |        label, definition, and a one-line sketch that anchors every field
  |        agent below it. It may not write a field value or a gap marker.
  |
  +-- 3. FIELD AGENTS ........ one per researched field, bounded parallel
  |        Each asks its field several independently phrased questions and
  |        admits a value only when they agree, then puts the agreed value back
  |        as a contrary question to see if it survives.
  |
  +-- 4. ASSEMBLY ............ deterministic Python
           No agent writes RDF anywhere in this project.
```

**Agreement is the admission gate.** One overview is a guess. Several differently-worded
overviews that agree, each grounded in a live search and each citing pages, plus a contrary
question that fails to overturn the answer, is real evidence. Disagreement returns *no
value*, because breaking a tie by taking the first answer throws away the only check this
path has.

Two answers are always refused: one produced without a single web search, and one that
cites no page. Both are indistinguishable from the model answering out of memory.

**Every field gets a turn.** The session ledger reserves an economy allocation for each
field still to run, so a field at the end of the worklist is researched rather than
starved by the ones before it.

**Failures are isolated.** A field agent that dies, times out, or returns nonsense costs
exactly one declared gap. It never corrupts a sibling field and never fails the model.

**You pay for a model once.** Re-asking a complete card spawns nothing. Re-running one with
gaps researches only the gaps — `refine` is the same code path with a restricted worklist.

## Review and approval

```
Draft ---------> NeedsReview ---------> Approved
        passes              promote() re-validates from
        draft-stage         scratch and records who approved it
        validation
```

`promote()` never trusts a stored status. It re-runs the approval-stage validator against
what is actually in the graph, so a forged `NeedsReview` gets nowhere. Approval requires a
named human and moves the record from `models_draft.ttl` to `models_approved.ttl`.

Card completeness, pricing readiness, benchmark readiness and report approval are separate
states and none implies another.

Retrieval is **approved-only by default**, at every entry point. A draft can be returned,
but only when a caller explicitly asks and only ever labelled `UNAPPROVED DRAFT`.

## Benchmark evidence

Historical Murex valuations are extracted from the source validation reports and kept with
their provenance — document hash, page, table, row. These reports caption their tables
*underneath* them, so a caption claims the rows above it; the index of tables is excluded
because it names tables rather than being one.

A case is executable only once its valuation date, schedules, curve nodes, fixing history
and quotation are established. Until then it is **blocked**, and says exactly what is
missing. The presence of a numeric valuation is not enough to promote one.

Imports are content-addressed and idempotent: re-running the extractor updates nothing and
deletes nothing.

## The workbench

```
python workbench_server.py     # http://127.0.0.1:8765/quant_model_view.html
```

- **Reports** — submit a workbook, watch it be identified, and read the validation reports
  it produced. Benchmark cases list what blocks each one. Every report previews as HTML and
  exports as a Letter-sized PDF.
- **Model cards** — every field with its disposition and *how it was established*: the
  consensus count, the confidence it was admitted at, the cross-examination verdict, the
  source. A 3-of-3 cross-examined fact reads differently from a bare 2-of-3, which is the
  difference that should drive scrutiny. Methodology renders as ordered steps. Any field
  can be edited by hand — through the same shape check the pipeline uses, and stamped as
  human-entered so the two are never blended. A report links straight to the card it used.
- **Knowledge graph** — models and the shared nodes between them, across all thirteen list
  fields, pan/zoom, click anything. A card opens the graph focused on itself.
- **Internal tools** — research a model, ingest up to six original PDFs, and read the
  append-only research log. These build the knowledge a report is written from; none of
  them appears in a report.

## Layout

```
model_schema.py      the card contract: fields, shapes, dispositions, validators.
model_graph.py       records <-> RDF, shared-node interning, promotion.  Deterministic.
model_research.py    coordinator + field agents + consensus.  The only module that spends money.
model_retrieval.py   resolve(name) -> node, get_model(node) -> everything.
model_cards.py       versioned card operations over the RDF writer.
retrieval_agent.py   natural-language front door over four tools.

pricing_engine.py    registered QuantLib adapters and the comparison rules.
workbook_execution.py  .xlsx inspection, binding validation, isolated Excel recalculation.
workflow_service.py  submissions, bindings, benchmarks, jobs, pricing runs, reports.
workflow_api.py      HTTP surface for the workflow, beside the existing internal tools.
workbench_store.py   additive SQLite persistence; immutable evidence stays immutable.
workbench_types.py   the shared wire contracts.
report_templates.py  the two source-matched report templates and the PDF export.

validation_database.py  PDF -> tables, values and legacy candidates, with provenance.
benchmark_extract.py    position-aware benchmark import, content-addressed.
document_to_graph_claude.py  bounded original-PDF ingestion for one model
workbench_server.py  allow-listed local API for the browser workbench.

models_draft.ttl     unapproved records
models_approved.ttl  records a named human has reviewed
output/murex_validation.sqlite   extraction evidence and the workflow records
```

The `qf:` vocabulary is **local to this repository**. It is not a published standard and
must never be presented as one.

## Resolution

`resolve()` is tiered and stops at the first hit: exact name, then acronym and alias
(a lexical guarantee — `sabr` must reach SABR every time, not whenever an embedding agrees),
then identity coverage, then a fuzzy match over the node's full card with an optional
embedding re-rank.

The coverage tier is the important one. It used to be a plain intersection, so one shared
token was enough — a live query for *"Merton's 1974 structural credit model"* matched
Black-Scholes-Merton on the surname alone and was returned, labelled APPROVED, as the
answer to a question about corporate debt. The query must now **cover** a record's identity,
not merely touch it.

## Running it

```
pip install -r requirements.txt
python -m pytest tests/ -q          # offline: no network, no spend
```

The embedding model is optional. Without it, resolution degrades to its lexical tiers,
which answer every nominal query on their own. The PDF export needs a Chromium-based
browser and the Excel recalculation path needs Excel; the tests that need either skip
themselves where it is absent.

```
python model_graph.py validate                          # every record, draft stage
python model_graph.py export                            # refresh the workbench's view data
python model_graph.py approve "<model>" --approver "<name>"
python model_graph.py flag-gap "<model>" <field> [--applicable]
python model_research.py batch --models models.txt --budget 4.50
python retrieval_agent.py "How does Heston relate to Black-Scholes?"
```

Research costs real money: roughly $2–3 per model for a full pass, and nothing at all
thereafter. Pricing, workbook execution, extraction and reporting are entirely local.

## What this replaced, and why

The previous version carried 14 fields, a trimmed external ontology, OWL-RL classification
axioms, a 217-line SHACL shapes file and a ~4,200-line hybrid-vector GraphRAG retrieval
stack.

Four of those fields existed mainly to feed the axioms — and were the fields research most
often failed to establish, because no journal article says *"the BGM model belongs to the
market-model family"* in those words. With them gone the reasoner had nothing left to
entail, and SHACL was validating nine fields that one readable Python function validates
better, because it can express the draft-versus-approval distinction directly. With that
ontology gone and one model being one node, there was nothing left for a ranking pipeline
to rank.

The ten-field record that replaced it was a knowledge base. The fifteen-field card that
replaced *that* is a contract: it is the thing an AI is told to populate, the thing an
adapter is selected against, the thing a report is written from, and the thing a graph is
traversed over — one definition, not four that drift.
