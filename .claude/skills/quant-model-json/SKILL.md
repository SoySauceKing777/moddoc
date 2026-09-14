---
name: quant-model-json
description: "Assemble source-backed quantitative-model evidence into the governed JSON record used by the deterministic RDF builder."
---

# Quant Model Json

Use this skill when coordinating research evidence for a quantitative finance model. Produce one
JSON object only; never produce Turtle, RDF, Python, Markdown, or invented citations.

## Required record

Populate these fields:

- `uri_local_name`, `label`, `definition`
- `rdf_types`, `model_family`, `numerical_method`
- `requires_exercise_convention`, `supports_early_exercise`
- `applies_to`: the FIBO instrument class(es) the model prices (see "Instrument link" below)
- non-empty `inputs`, `outputs`, `assumptions`, `limitations`, and `equations`
- `calibration_parameters` when supported; use an empty array only when the sources do not discuss calibration
- `implementation`
- non-empty `sources`
- `not_determined`: an array naming any required field you could NOT establish from the
  supplied evidence (see "Gaps are data" below). Use `[]` when nothing is missing.
- `not_applicable`: an array naming any required field that is meaningless for this kind of
  model, so no later research could ever close it. Use `[]` when none are.

## Instrument link

`applies_to` is a closed vocabulary, not free text. Every entry must be copied exactly from
this list, which is the whole set of instrument classes the project's FIBO profile declares:

- `fibo-der-drc-opt:EquityOption`
- `fibo-der-drc-opt:VanillaOption`
- `fibo-fbc-fi-fi:Option`
- `fibo-der-rtd-irswp:FixedFloatInterestRateSwap`
- `fibo-der-rtd-irswp:InterestRateSwap`
- `fibo-der-drc-swp:RatesSwap`
- `fibo-der-drc-swp:Swap`
- `fibo-fbc-fi-fi:DerivativeInstrument`
- `fibo-fbc-fi-fi:FinancialInstrument`

Pick the most specific class a source actually shows the model pricing, and give at most two.
Never write a class that is not on the list. The builder resolves a CURIE by its prefix, so an
invented-but-plausible name like `fibo-der-drc-opt:BarrierOption` produces a syntactically
perfect URI that resolves to nothing - the record is then rejected outright.

Two different empty states, and the difference matters:

- The model prices a contract this list cannot name (a swaption, a cap or floor, a credit
  default swap): omit `applies_to` and name it in `not_determined`. Closing that gap means
  extending the FIBO profile, and someone has to see it to do that.
- The model prices no contract at all (discounted cash flow, a leveraged buyout, a hazard-rate
  survival model): omit `applies_to` and name it in `not_applicable`. No research will ever
  produce an answer, so it must not sit in the queue as though it might.

## Gaps are data, not blanks to fill

A `COVERAGE` object accompanies the specialist packets, marking each field `populated`,
`empty_confirmed`, or `not_determined`. The three mean different things and must be treated
differently:

- **populated** - a specialist produced a claim; use it.
- **empty_confirmed** - a specialist that owns the field ran successfully and found nothing. An
  empty array here is a genuine finding about the model (Monte Carlo really has no calibration
  parameters).
- **not_determined** - every specialist that could have supplied the field failed this run. You
  have no evidence about it either way.

For a `not_determined` field: **omit it and name it in `not_determined`.** Do not supply a value
from your own knowledge, however confident you are, and do not quietly emit an empty array - an
empty array is a claim that the model has none, which you are not in a position to make.

This rule exists because of a real failure. On a Variance Gamma run the `method` specialist timed
out; the record still asserted European exercise, `supports_early_exercise: false`, and zero
calibration parameters. All three passed SHACL and became a NeedsReview draft indistinguishable
from a fully-researched one. A missing answer that announces itself is far more useful than a
plausible one that does not.

Every source must include `id`, `title`, `creators`, `year`, `venue`, `pages`, `url`,
`source_type`, `retrieval_date`, and `claim_text`. Every assumption, limitation, and equation
must contain an `evidence_ref` matching a source `id`.

## Evidence rules

1. Preserve exact model identity. Do not substitute a related model or superclass.
2. Prefer the original peer-reviewed paper for identity and definition, then use authoritative
   follow-up papers for calibration, numerical methods, and limitations.
3. Use short ASCII PascalCase identifiers for ontology values. Put explanations in labels,
   definitions, descriptions, and claim text.
4. If a source supports the dynamics but does not safely expose a full formula, create an
   equation entry with `qualitative_only: true` and explain the supported dynamics. Never invent
   mathematical notation.
5. Make inputs, outputs, assumptions, and limitations explicit rather than leaving them implicit
   in a paper summary.
6. Normalize mojibake and citation formatting, but do not silently fill missing bibliographic
   data. Use the source URL or DOI when available.

Before returning, check that all evidence references resolve, all required arrays are populated,
and at least one source directly identifies the requested model. If that cannot be established,
return `{"insufficient_evidence": true, "reason": "..."}` instead of a partial record.

The Python pipeline remains authoritative: this skill supplies structured evidence, while SHACL,
provenance checks, and deterministic Turtle construction decide whether a draft is valid.
