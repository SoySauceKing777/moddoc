# ModDoc — a source-backed knowledge graph of quantitative models

Name a model. If the graph knows it, you get the complete record instantly. If it does
not, a coordinator agent works out which model you mean, eight field agents research one
field each on the live web, and the answer becomes a node — reviewable, cited, and free
from then on.

```
python model_research.py research "Derman-Kani implied binomial tree"   # builds the node
python model_retrieval.py get "Derman-Kani"                             # everything, instantly
python workbench_server.py                                              # review it in a browser
```

## What a record holds

Ten fields. Not fourteen, not forty.

| | |
|---|---|
| `label`, `definition` | what the model is, and what separates it from its family |
| `instruments` | what it is actually applied to — free text, worded as the sources word it |
| `equations` | the governing mathematics, as LaTeX from a page that showed the formula |
| `inputs`, `outputs` | what you supply, what you get |
| `calibration_parameters` | what is fitted to market data, as distinct from observed inputs |
| `assumptions`, `limitations` | what must hold, and where it breaks |
| `sources` | where a reviewer goes to check |

Every field that is *not* populated is explicitly declared, either `not_determined`
(research could not establish it — a task) or `not_applicable` (meaningless for this kind
of model — a finding). Silence is the one state the validator refuses.

**A draft is allowed to be incomplete. It is not allowed to look complete.**

## Why it is a graph and not a folder of records

Per-model children belong to their model: `qf:HestonModel_Cp_MeanReversionSpeed` carries
Heston's own definition of kappa and Heston's own evidence for it.

Two kinds of node are **shared**, and they are what traversal runs on:

```
qf:Instrument_EquityOption      <- every model that prices equity options points here
qf:Concept_MeanReversionSpeed   <- every model with that parameter points here
```

So *"which models price swaptions"* and *"which models share this parameter"* are single
hops. The vocabulary grows on its own as research runs — nothing is pre-declared, which is
exactly what the previous closed instrument list could not do: it had no admissible
value for a swaption, a cap, a CDS, or a whole company.

```
python model_retrieval.py neighbors "Heston model"
```

## The research pipeline

```
research_model("Derman-Kani implied binomial tree")
  |
  +-- 1. GRAPH CHECK ......... no LLM, no network
  |        A complete node returns here. Zero agents, zero cost.
  |
  +-- 2. COORDINATOR AGENT ... identity ONLY
  |        label, definition, and a one-line sketch that anchors every field
  |        agent below it. It may not write a field value or a gap marker.
  |
  +-- 3. FIELD AGENTS ........ eight, one per field, bounded parallel
  |        Each asks its field THREE independently phrased questions and admits
  |        a value only when they agree, then puts the agreed value back as a
  |        contrary question to see if it survives.
  |
  +-- 4. ASSEMBLY ............ deterministic Python
           No agent writes RDF anywhere in this project.
```

**Agreement is the admission gate.** One overview is a guess. Three differently-worded
overviews that agree, each grounded in a live search and each citing pages, plus a contrary
question that fails to overturn the answer, is real evidence — weaker than a cited paper,
far stronger than an unsourced assertion. Disagreement returns *no value*, because breaking
a tie by taking the first answer throws away the only check this path has.

Two answers are always refused: one produced without a single web search, and one that
cites no page. Both are indistinguishable from the model answering out of memory.

**Failures are isolated.** A field agent that dies, times out, or returns nonsense costs
exactly one declared gap. It never corrupts a sibling field and never fails the model.

**You pay for a model once.** Re-asking a complete node spawns nothing. Re-running one with
gaps researches only the gaps — `refine` is the same code path with a restricted worklist,
not a second pipeline.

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

Retrieval is **approved-only by default**, at every entry point. A draft can be returned,
but only when a caller explicitly asks and only ever labelled `UNAPPROVED DRAFT`.

## The workbench

```
python workbench_server.py     # http://127.0.0.1:8765/quant_model_view.html
```

- **Records** — every field with *how it was established*: the consensus count, the
  cross-examination verdict, the source. A 3-of-3 cross-examined fact reads differently
  from a bare 2-of-3, which is the difference that should drive scrutiny. Gaps render
  distinctly from values. Any field can be edited by hand — through the same shape check
  the pipeline uses, and stamped as human-entered so the two are never blended.
- **Research a model** — a text box. Type a name, watch eight agents fan out live with a
  running cost, and the node appears. No code change, no schema change, no new vocabulary
  entry.
- **Knowledge graph** — models and the shared nodes between them, pan/zoom, click anything.
- **Research log** — append-only audit trail.

## Layout

```
model_schema.py      the fields, the value shapes, the validator.  Everything imports this.
model_graph.py       records <-> RDF, shared-node interning, promotion.  Deterministic.
model_research.py    coordinator + field agents + consensus.  The only module that spends money.
model_retrieval.py   resolve(name) -> node, get_model(node) -> everything.
retrieval_agent.py   natural-language front door over four tools.
workbench_server.py  allow-listed local API for the browser workbench.

models_draft.ttl     unapproved records
models_approved.ttl  records a named human has reviewed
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
which answer every nominal query on their own.

```
python model_graph.py validate                          # every record, draft stage
python model_graph.py approve "<model>" --approver "<name>"
python model_graph.py flag-gap "<model>" <field> [--applicable]
python model_research.py batch --models models.txt --budget 4.50
python retrieval_agent.py "How does Heston relate to Black-Scholes?"
```

Research costs real money: roughly $2–3 per model for a full eight-field pass, and nothing
at all thereafter.

## What this replaced, and why

The previous version carried 14 fields, a trimmed external ontology, OWL-RL classification
axioms, a 217-line SHACL shapes file and a ~4,200-line hybrid-vector GraphRAG retrieval
stack.

Four of those fields existed mainly to feed the axioms — and were the fields research most
often failed to establish, because no journal article says *"the BGM model belongs to the
market-model family"* in those words. With them gone the reasoner had nothing left to
entail, and SHACL was validating nine fields that one readable Python function validates
better, because it can express the draft-versus-approval distinction directly. With that
ontology gone and one model being one node, there was nothing left for a ranking pipeline to rank.
