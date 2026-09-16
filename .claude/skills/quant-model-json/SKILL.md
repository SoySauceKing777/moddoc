---
name: quant-model-json
description: "Assemble source-backed quantitative-model evidence into the governed JSON record the deterministic RDF builder consumes. Use when coordinating research for a quant finance model by hand, or when writing a record without the agent pipeline."
---

# Quant model record

One model, one JSON record, ten fields. `model_graph.build_model_graph()` turns it into
triples; nothing else writes RDF, and no agent ever does.

Normally you do not assemble this by hand — `python model_research.py research "<name>"`
runs a coordinator plus one agent per field and produces it. Use this skill when writing a
record manually, when repairing one, or when you need to know exactly what the builder
will accept.

## The record

```json
{
  "label": "Heston Model",
  "definition": "One or two sentences: what it is, what it does, and what separates it from the wider family it belongs to.",

  "instruments":            [{"local_name": "EquityOption", "label": "equity option"}],
  "equations":              [{"local_name": "VarianceProcess", "label": "variance process",
                              "definition": "one sentence", "latex": "dv_t = \\kappa(\\theta - v_t)dt + \\xi\\sqrt{v_t}dW_t"}],
  "inputs":                 [{"local_name": "SpotPrice", "label": "spot price", "symbol": "S", "definition": "one sentence"}],
  "outputs":                [{"local_name": "OptionPrice", "label": "option price", "symbol": "C", "definition": "one sentence"}],
  "calibration_parameters": [{"local_name": "MeanReversionSpeed", "label": "mean reversion speed", "symbol": "kappa", "definition": "one sentence"}],
  "assumptions":            [{"local_name": "NoArbitrage", "label": "no arbitrage", "definition": "one sentence"}],
  "limitations":            [{"local_name": "NoJumps", "label": "cannot fit short-dated smile", "definition": "one sentence"}],

  "sources": [{"id": "lit-1", "title": "A Closed-Form Solution for Options with Stochastic Volatility",
               "creators": "Steven L. Heston", "year": 1993,
               "url": "https://doi.org/10.1093/rfs/6.2.327",
               "source_type": "Literature", "source_role": "original"}],

  "not_determined": [],
  "not_applicable": []
}
```

`label` and `definition` are required and can never be a gap. Every other field is either
populated or declared.

## Naming

- `local_name` — the full conventional English name, PascalCase. `MeanReversionSpeed`, not
  `Kappa`, not `K`. It becomes the node's URI and is what item-level agreement is counted
  by, so two answers calling the same thing `H` and `Hurst` count as two different things.
- `label` — the same name written normally: "mean reversion speed".
- `symbol` — the notation, on its own. A live run put the symbols in `label` and produced a
  record whose inputs read `S`, `K`, `T`, `r`, `q`, `σ`: correct, and unreadable.
- `latex` — only for equations, and only when a cited page actually shows the formula. A
  string with no operator in it is dropped, because an agent that could not find the
  formula sometimes echoes the label instead.

## Every source needs a URL

`id`, `title`, `url` are required; `creators`, `year`, `source_type`, `source_role` are
kept when present. A source without a resolvable URL is refused outright. The whole point
of the review gate is that a human can open the citation and check it, and one nobody can
open is indistinguishable from one that does not exist.

`source_type` is free text, but two values carry meaning downstream:

- `Literature` — a real publication.
- `AIOverview` — a web-grounded synthesis, written by the research pipeline with
  `source_role: "discovery"`. Weaker than a cited paper, far stronger than an unsourced
  assertion, and always visibly labelled so a reviewer can tell which is which.

## Gaps are data, not blanks to fill

Every field that is not populated must be named in exactly one of:

- **`not_determined`** — research could not establish it. This is a task; it blocks
  approval and stays on the queue.
- **`not_applicable`** — the field is meaningless for this kind of model. A discounted
  cash flow valuation calibrates nothing; a swap model prices no option. This is a finding,
  not a task, and it passes approval.

Leaving a field silently empty is the one thing the validator refuses. A draft is allowed
to be incomplete — that is what "draft" means. What it is not allowed to do is look
complete when it isn't.

**Do not supply a value from your own knowledge, however confident you are, and do not
quietly emit an empty array.** An empty array is a claim that the model has none of that
thing, which is a real assertion requiring real evidence.

This rule exists because of a real failure. On a Variance Gamma run one specialist timed
out; the record still asserted an exercise convention, an early-exercise flag, and zero
calibration parameters — none of them researched. All three passed validation and became a
NeedsReview draft indistinguishable from a fully-researched one. A missing answer that
announces itself is far more useful than a plausible one that does not.

## Review status is not yours to set

`build_model_graph` writes `Draft` unconditionally. `write_record` promotes it to
`NeedsReview` only if `validate_record(stage="draft")` passes. `Approved` is reachable only
through `model_graph.promote()`, which re-runs the approval-stage validator from scratch
against what is actually in the graph and records who approved it. Do not put a
`review_status` in the record.

## Where authority actually lives

The Python pipeline is authoritative. This skill supplies structured evidence;
`model_schema.coerce_value` decides what is well-formed, `model_schema.validate_record`
decides whether it may advance, and `model_graph.build_model_graph` decides what becomes a
triple. If the two disagree, the code is right and this file needs updating.
