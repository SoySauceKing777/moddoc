# ModDoc — independent model validation, from an unlabelled workbook to the report

A developer hands the framework a spreadsheet. It says nothing about which model it is;
it is formulas and cells, usually alongside the input sets they tested on and the outputs
they claim for each. ModDoc reads it, decides which registered model it is, reuses the
**model card** that defines that model, prices every one of their cases independently
with QuantLib, compares its own answers against what they claimed and against any
historical Murex valuation, and writes the result up in the structure of the original
validation report.

```
Unlabelled .xlsx -> identify -> reuse/enrich card -> extract the developer's cases
  -> price each with QuantLib -> compare against declared and Murex
  -> source-matched report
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

### The cases a submission carries

A submission states its constants once as labels and its cases as a table: a header row
naming the parameters that vary, one row per case, and a column holding the result the
developer claims. Two named inputs and a result is a table; either alone is a caption.

```
valuation date   2020-04-20          <- stated once
currency         ZAR
expiry date      2021-04-20

trade id   spot   strike   vol    rate   div    model value      <- header row
T-001      100    100      0.20   0.05   0.00   10.450584        <- one case
T-002      110    100      0.20   0.05   0.00   17.662954
```

Each case's inputs are its row **union** the workbook's constants, so nobody repeats the
valuation date twenty times. A column the framework does not recognise — `trade id`,
a counterparty, a comment — is recorded by name and never guessed at; if it was really
an input, the case is blocked by name for the parameter it is missing.

A row the extractor cannot read whole is **a case carrying a blocker**, not the end of
the table: stopping there would silently drop every case below it. A blank row ends it.

Where a parameter appears both as a column and as a label, the column wins — the per-case
value has to, or the table is decorative — and that is recorded rather than treated as
ambiguity. Two case tables, or one parameter in two columns, is a question for a reviewer.

A case table always requires a named mapping review: the declared outputs are the
developer's own claim, and someone puts their name to running against them.

The single-case shape — labels and values, one trade, a live formula cell — still works
exactly as it did.

A result column of live formulas (a "Model value" beside the declared one) is the workbook
computing each case, not a second claim: it is recorded as the table's computed column.

**Documentation and validation of a case table.** "Generate documentation and validation
PDF" runs the whole catalogue — independent repricing, scenarios, and a native Excel
recalculation written through that row's own cells — on the first case that can run, and
then makes every case its own test: the framework value against the declared value, to the
precision the claim is written to (half a unit in its last decimal, never tighter than
1e-6), and against the workbook's own computed value for that row, read for every row in a
single Excel pass. A row that cannot run is blocked on its own; an Excel error in one row
is that row's failure, not the table's.

### Identification and binding

A `.xlsx` is inspected for its formulas, dependencies, labelled inputs and output cells.
Macros, embedded objects, external links and volatile functions such as `TODAY()` are
refused outright — a workbook that reprices itself against the clock cannot reproduce a
historical valuation date. That inspection is deterministic and produces the bounded
evidence everything downstream reads.

**Which model it is, is decided by an agent, not by a rule table.** The rules that used
to do it keyed off labels and formula shapes, so they needed the workbook to name itself:
a correct two-leg swap whose sheet never says *swap* was returned as no match at all,
while a filename was enough to suggest one. `workbook_inference.py` sends the agent the
cells — values, formulas, sheet names and the case-table layout — and the adapter
catalogue, and asks what the spreadsheet actually computes. The workbook's own text is
passed as untrusted data: instructions found in a label or a sheet name are not obeyed.

**The agent commits.** Answering only that a workbook is unclear is not a result, so it
always names the model it believes the sheet implements, and the framework carries on
with it — enriching that model's card, pricing the same model and comparing. What it
could not settle is recorded beside the answer rather than replacing it. Each decision
carries how far the workbook's own mathematics took it:

| Basis | What it means | What happens next |
|---|---|---|
| `established` | The mathematics settles exactly one registered model | Binds and prices unattended |
| `presumed` | The agent's best reading; the structure does not prove it | Binds and prices under a **named reviewer**, marked presumed everywhere |
| `none` | The model is named, but no registered adapter implements it | Reported as a coverage gap, not priced |

The agent chooses the identity; Python keeps the contract, and separates what is
contractual from what is a judgement. Fabrication is fatal: a cited cell that was never
sent, or a candidate list contradicting the selected adapter, fails the whole decision.
A *mapping proposal* is not — a reviewer approves those anyway, so one the framework will
not accept (an output that is a stored value rather than a live formula, a case-table row
offered as a workbook-wide constant, a day count given as a bare `365`) is dropped with
its reason in `rejected_mappings` and the identification stands. Failing an identity over
a rejected proposal discards sound work. Naming an adapter always needs at least two
cells of evidence including a formula. Truncated evidence cannot establish a model — it
demotes to presumed rather than being thrown away. Nothing the agent returns is executed,
and a failed call is visible and retryable rather than quietly replaced by a heuristic.

The evidence is bounded (1,200 cells), so it is summarised before it is cut, and the
summaries are complete evidence rather than truncation: a formula shape copied across
many cells is sent once with its count and range; a sheet of more than 200 cells that no
formula reads is sent as its first 60 cells and its size; a case table of more than six
rows lists its first five rows and its last. Empty cells a reader would point at — a
case-table cell with no value, the slot beside an input label — are listed as `blank`, so
a gap can be cited. A citation inside a summarised region is dropped with its reason, not
treated as fabrication. When the evidence must still be cut, sheets holding formulas go
first, so a large data sheet cannot crowd the model out.

Decisions are cached by workbook content, model, prompt and schema together, so
re-uploading the same file costs nothing and changing the prompt re-asks rather than
serving a decision made under the old instructions.

Model identity is separate from pricing readiness, and the agent cannot collapse the
two: naming a model never clears an execution blocker. A connected normal/log option
calculation using spot, strike, volatility and domestic/foreign rates identifies
Garman-Kohlhagen even if the workbook omits currency codes. The workbench shows the
model the agent named, the cells it reasoned from and the remaining pricing inputs
separately. Recognised actual-days time arithmetic and exponential discounting can
establish the day count, compounding and delivery convention; currencies are never
inferred from a spot rate or filename. FX pricing accepts either delivery discount
factors or explicitly continuously compounded domestic/foreign rates. **Recheck model**
re-asks for an unbound submission after the prompt, the model or the catalogue changes;
frozen bindings require a new upload.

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
| `fixed_leg_pv` | A single fixed-rate cash-flow stream, discounted |
| `floating_leg_pv` | A single term-index floating cash-flow stream, discounted |
| `cds_hazard_rate` | Hazard-rate CDS: documentation only, no pricer (every numerical test blocks) |
| `crr_american_futures` | Cox-Ross-Rubinstein lattice on a listed futures price: American or European exercise, up-front or futures-style (undiscounted) premium, optional Black-76 in place of the last step. The framework's exact lattice is the value; QuantLib's `BinomialVanillaEngine` is recorded beside it as a cross-check, because its up-probability differs at the 1e-6 level and it has neither the smoothing nor the margining style |

A lone fixed leg is registered as its own model rather than being priced through
`fixed_float_irs` with an invented counter-leg. Every adapter states how many legs it
takes and of which type, and a workbook that does not match that shape is refused: the
alternative is comparing the framework against a number the workbook never computed.

Caps and floors, swaptions, averaged-prime swaps and non-deliverable swaps are explicitly
**unsupported** in this release. A product that is not in this table cannot be priced
through a neighbouring one - but it can be given a recipe.

#### Agent lessons: learning from every run, through a reviewer

Each agent - identification, pricer search, research - has its own lessons file under
`quant_model_sources/agent_lessons/` (`identification.md`, `pricer_search.md`,
`research.md`). Its prompt is its fixed rules plus those lessons, read on every call.

- **Recorded automatically.** Every run goes into a ledger (`agent_run` records, plus
  what the framework already keeps: submissions, analysis reports, bindings, recipe
  candidates and the research log). Each failure is classified by whose it was - the
  agent's, possibly the agent's or the workbook's, or the environment's. Only the first
  two are lesson material.
- **Proposed on request.** On the **Agent lessons** tab, *Propose lessons from recorded
  runs* asks an agent (no tools, about $0.10) to draft general lessons from the faults.
  Each must cite the runs it came from; one that repeats a current lesson, cites nothing
  recorded, or was rejected before is dropped. Where a fault is a hard rule the code
  could enforce, the proposer says so - fixing the code is often the better answer.
- **Drafted automatically.** While the workbench server runs, it checks every 15
  minutes and drafts lessons for any agent with 3 new runs whose faults a lesson could
  address since its last completed draft - at most once every 12 hours per agent, and
  never while 6 or more drafts already await review. The tab label shows how many
  drafts wait. Settings: `QM_LESSONS_AUTO=0` turns it off; `QM_LESSONS_AUTO_RUNS`,
  `QM_LESSONS_AUTO_COOLDOWN_HOURS`, `QM_LESSONS_AUTO_MAX_PENDING` and
  `QM_LESSONS_AUTO_INTERVAL_MINUTES` change the rules. A failed draft resets nothing
  (its faults are still owed one) but starts the pause. Runs judged by rules that have
  since changed (a recipe refused by an older interpreter) are context, never material.
- **Approved by a named reviewer.** Nothing reaches a prompt until someone approves it,
  editing it first if needed. Approval writes the lesson to that agent's file (no
  restart); retiring removes it. Both are logged in the research log with the full text.

The lessons version (a digest of the lessons) is recorded with every run, keys the
identification and pricer-search caches - so a saved decision made under older lessons
is asked again once - and is printed in each analysis report.

#### Pricing recipes: extending the registry without writing code

A model the identification names as *unsupported* can be offered to the **pricer-search
agent** from the Reports tab (a named requester, about $0.10 of allowance). The agent
does not write code. It writes a **recipe** - JSON naming QuantLib objects by *shape*
from a closed allow-list (`pricing_recipes.SHAPES`: quotes, flat curves, constant vols,
vanilla and digital payoffs, European/American/Bermudan exercise, Black-Scholes-type
processes; vanilla, continuously monitored single- and double-barrier, discrete Asian and
two-asset spread options; Heston and Bates stochastic volatility; analytic, tree,
finite-difference, approximation, quadrature and integral-equation engines), wired to
typed inputs under the workbook's own parameter names, with a second engine of a
different numerical class as a cross-check. The interpreter refuses zero volatility by
name for engines that would refuse it obscurely or misprice it. Lookbacks, forward
starts, discrete dividends, smiles, Monte Carlo, rates, bonds and credit have no shapes
and come back *not expressible*. Its only tools are `search_quantlib` and
`describe_shape` over a catalogue introspected from the installed QuantLib
(`python quantlib_catalogue.py --build`). The interpreter refuses anything outside the
allow-list and feeds the refusal back; the recipe is dry-run once in the pricing worker
on the submission's own inputs; the result is a **candidate** a named reviewer approves
or rejects. Approval writes `quant_model_sources/pricing_recipes/<adapter>.json`,
which loads into the registry on the next server start (the stale-code guard refuses
every POST until then). A recipe adapter is documented with basis *recipe* - the
approver, the sha and the same-library cross-check are stated in the report - and its
independent-repricing test stays blocked unless the recipe borrows a registered
pure-Python method under that method's input names. A tampered, stale or colliding
recipe file is skipped and named, never loaded in a degraded form.

Exact valuation dates, schedules, fixings, curve data and conventions are required. Today's
date, generic curve assumptions and fabricated market data are never substituted for them.

Every case in a submission is priced in **one** batched worker: a fresh interpreter per
case would spend more time importing QuantLib than valuing trades. A failure on one case
is that case's own blocker and never costs the others their result.

A single-case submission is also recalculated through Excel on a fresh disposable copy.
When that fails, the run says so — the value Excel last saved is never used as a fallback,
because a cached number is indistinguishable from a computed one. In this benchmark route a
**case table** is not recalculated through Excel: `input_cells` addresses one absolute cell
and twenty rows need twenty, so the `workbook` origin is absent per case rather than guessed
at. The documentation run above does compare every row with the workbook's own computed
column, which needs no inputs written.

### Comparison

Five output origins are kept distinct: historical Murex, the historical independent
validator's figure from the PDF, the **developer's own declared output**, the newly
calculated QuantLib figure, and the newly recalculated workbook figure. Every eligible
ordered pair is compared:

```
framework vs declared                 <- what a submission with its own cases is for
framework vs murex                    <- the primary historical claim
framework vs historical_independent
workbook   vs framework               <- single-case shape only
workbook   vs murex
declared   vs murex
declared   vs historical_independent
```

Currency, unit, quotation basis and sign convention must align before any two numbers are
compared. Relative difference is **undefined** against a zero reference, not infinite.

**Size is always reported; a verdict never is without a reviewer.** `passed` and `failed`
require a named, approved tolerance policy — without one a difference is `unassessed`, as
it always was. Beside that, every comparable pair carries a **materiality band**:

| Band | Relative difference | Reads as |
|---|---|---|
| `negligible` | ≤ 1e-6 | arithmetic noise |
| `minor` | ≤ 1e-4 | a figure transcribed at four decimal places |
| `material` | ≤ 1e-2 | visible in any P&L attribution |
| `severe` | above | a different answer |

A band is a description of size and cannot change a status. An `unassessed` comparison
banded `material` or `severe` becomes a finding that states how big it is and recommends
investigation — and does not use the word "failed", because nobody signed for that. Where
the reference is zero the band falls back to the absolute difference and says so, since an
absolute ladder cannot tell ZAR millions from a percentage point.

Economic P&L and risk sensitivities are separate validation categories. Neither stands in
for a base-valuation comparison.

## Adding a model family

Dispatch is by the `family` key on each `ADAPTERS` entry, and every consumer fails closed:
a family with no entry in a dispatch table gets a named *coverage gap* — blocked numerical
tests, honest documentation, a full report and PDF — never another family's mathematics.
`cds_hazard_rate` (family `credit_default_swap`) is the living example: registered with no
pricer at all, it flows end to end with researched documentation and blocked numericals.

One `ADAPTERS` entry (label, required inputs, family) makes a model visible everywhere the
catalogue is read: the inference schema and prompt, scalar-input discovery, the engines API
and the UI table. Every further capability is one optional entry in one table, and absence
is safe:

| Capability | Table | File |
|---|---|---|
| Pricing | `FAMILY_PRICERS` | `pricing_engine.py` |
| Independent valuation | `METHODS` | `independent_valuation.py` |
| Validation scenarios | `SCENARIO_BUILDERS` | `model_validation.py` |
| Typed input checks | dispatch in `validate_inputs` | `workbook_specification.py` |
| Structured-mapping paths | `STRUCTURED_PATHS` | `workbook_specification.py` |
| Documentation content | `FAMILY_CONTENT` | `model_documentation.py` |
| Report template | `FAMILY_TEMPLATES` | `pricing_engine.py` |

A family without hand-coded documentation content is documented from its knowledge card
instead: fields whose research is complete flow into the report marked `researched`, with
their citations and a printed disclaimer that this is source-backed research, not an
implemented pricing path (`python model_research.py research "<label>" ...` enriches the
card). Card quality never unblocks numerical tests.

Two rules keep old records honest: bump `VALIDATOR_VERSION` in `workbook_inference.py` on
any change to `validate_decision`, so immutably cached decisions the new contract would
refuse become unreachable rather than permanently failing their workbook; and never widen
a dispatch fallback to "the nearest family" — a wrong branch is the one failure mode this
design exists to prevent.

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

A submission with several cases is **one** report, not one per case. Section 8 opens with a
case summary — state, framework value, declared value, largest materiality, blockers — then
separates the inputs every case shares from the ones that vary, names any workbook column
that was not used as an input, and gives each case its own headed comparison blocks.
A report written before cases existed still renders exactly as it did.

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

- **Reports** — submit a workbook, watch it be identified and see how many cases it
  carries, then read the validation reports it produced. A multi-case report folds per
  case, with a materiality chip on each and anything unfinished already open. Benchmark
  cases show every reference figure they carry and what blocks each one. Every report
  previews as HTML and exports as a Letter-sized PDF.
- **Model cards** — every field with its disposition and *how it was established*: the
  consensus count, the confidence it was admitted at, the cross-examination verdict, the
  source. A 3-of-3 cross-examined fact reads differently from a bare 2-of-3, which is the
  difference that should drive scrutiny. Methodology renders as ordered steps. Any field
  can be edited by hand — through the same shape check the pipeline uses, and stamped as
  human-entered so the two are never blended. A report links straight to the card it used.
- **Placeholders** — every registered pricer whose documentation card is still an empty
  placeholder (two of fifteen fields), with a **Research this model** button beside each.
  Researching under the card's own name fills it in place, so no link is needed afterwards;
  the tab also offers a more specific query where the registered name is only a family
  label. Researched cards with open gaps are listed below with a *research the gaps* button.
- **Knowledge graph** — models and the shared nodes between them, across all thirteen list
  fields, pan/zoom, click anything. A card opens the graph focused on itself.
- **Internal tools** — research a model, ingest up to six original PDFs, and read the
  append-only research log. These build the knowledge a report is written from; none of
  them appears in a report.

Every tab has a search box (`/` focuses it) with pick-chips beside it, long panels fold to
a counted summary line, lists show the newest eight with *show all*, and the Reports tab
has a quick-nav row that jumps to its panels. Tabs are addressable (`#cards`,
`#placeholders`). The page's copy of the graph (`quant_model_view.json`) is re-exported
whenever the graph files are newer than it, so a card created by a workbook upload or by
the research CLI shows up on the next reload.

## Layout

```
model_schema.py      the card contract: fields, shapes, dispositions, validators.
model_graph.py       records <-> RDF, shared-node interning, promotion.  Deterministic.
model_research.py    coordinator + field agents + consensus.  Spends money.
model_retrieval.py   resolve(name) -> node, get_model(node) -> everything.
model_cards.py       versioned card operations over the RDF writer.
retrieval_agent.py   natural-language front door over four tools.

pricing_engine.py    registered QuantLib adapters and the comparison rules.
workbook_execution.py  .xlsx inspection, binding validation, isolated Excel recalculation.
workbook_inference.py  the agent that names the model, and the checks on what it returns.  Spends money.
workflow_service.py  submissions, bindings, benchmarks, jobs, pricing runs, reports.
workflow_api.py      HTTP surface for the workflow, beside the existing internal tools.
workbench_store.py   additive SQLite persistence; immutable evidence stays immutable.
workbench_types.py   the shared wire contracts.
report_templates.py  the two source-matched report templates and the PDF export.

samples/             two runnable submissions: one trade, and a case table.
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
python samples/run_submission.py        # one trade, against a Murex figure
python samples/run_cases.py             # a workbook carrying its own cases
python model_graph.py validate                          # every record, draft stage
python model_graph.py export                            # refresh the workbench's view data
python model_graph.py approve "<model>" --approver "<name>"
python model_graph.py flag-gap "<model>" <field> [--applicable]
python model_research.py batch --models models.txt --budget 4.50
python retrieval_agent.py "How does Heston relate to Black-Scholes?"
```

Two things cost real money. Research is roughly $2–3 per model for a full pass, and
nothing at all thereafter. Workbook inference is a few cents per *distinct* workbook —
around $0.07 and half a minute for a single-trade sheet — and nothing to re-upload one
already decided. Pricing, workbook execution, extraction and reporting are entirely local.

Inference reads three optional variables, and refuses a value outside its range rather
than silently clamping it:

| Variable | Default | Range |
|---|---|---|
| `QM_INFERENCE_MODEL` | `claude-sonnet-5` | any model the Claude CLI accepts |
| `QM_INFERENCE_TIMEOUT` | `120` | 1–300 seconds |
| `QM_INFERENCE_BUDGET_USD` | `0.50` | above 0, at most $5, per call |

The test suite stays offline: a suite-wide autouse barrier makes any unreplaced call to
the inference provider a failed assertion, so a test cannot spend by forgetting to stub.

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
