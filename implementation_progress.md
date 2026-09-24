# Workbook inference through PDF delivery

Objective: implement the agreed seven-stage plan and verify the complete IRS path through PDF generation, while incomplete/unsupported submissions still receive honest documentation and applicable validation results.

## Required outcomes

- [x] Contextual input discovery; deterministic function support; typed missing values; dependency-based ambiguity handling.
- [x] Source-traceable scalar and structured extraction for legs, curves, schedules, fixings and conventions.
- [x] Calculation-grounded identity and separately recorded identification, completeness, execution, documentation and validation states.
- [x] Submission-specific technical documentation with equations, methodology, inputs/outputs, assumptions, limitations, sources, findings and reproducibility.
- [x] Executed validation catalogue: structural checks, arithmetic, independent pricing, sensitivities, invariants and boundary cases; explicit blocked/not-applicable/unassessed outcomes.
- [x] An integrated upload-to-report workflow and deduplicated actionable UI findings.
- [x] Complete IRS, incomplete example, duplicated summaries, erroneous formula and unsupported-model fixtures.
- [x] Regression suite, real inference, native Excel recalculation, report export and visual PDF verification.

## Verification record (2026-09-23)

End-to-end runs used an isolated store and artifact directory; the operational
`output/murex_validation.sqlite` was never touched.

**Complete floating-leg IRS** (`outputs/irs-complete-20260923/complete_floating_irs.xlsx`),
through the production worker path (`Workflow.analyse` subprocess):

- Real inference (claude-agent-sdk, $0.17): identity **established** as
  `fixed_float_irs`, full typed specification, no input issues, output measure
  fully resolved, no rejected mappings.
- Validation: **45/45 tests passed**, including independent repricing, native
  Excel recalculation (CalculateFullRebuild, twice), cash-flow and net-PV
  reconciliation, notional scaling, direction reversal, par rate, discount /
  projection / spread sensitivities, settlement inclusion/exclusion, matured
  flows, zero and negative rates, and missing-fixing rejection. Base valuation
  93,416.76682194 ZAR agreed between QuantLib 1.43, the independent DCF
  arithmetic and the workbook itself.
- Documentation: technical completeness **complete**, zero gaps.
- PDF: 27-page report exported; contents page numbers resolve, all twelve
  section headings present, findings and reproducibility hashes included.
  Copy: `outputs/e2e-verification-20260923/complete_floating_irs_report.pdf`.

**Incomplete fixture** (`outputs/irs-floating-leg-test-20260923/irs_floating_leg_test_case.xlsx`),
same worker path:

- Identity honestly recorded as a fixed-rate cashflow stream (unassessed), not
  upgraded to an IRS. `input_completeness` failed with the exact missing-input
  list; 15 numerical tests explicitly **blocked** with those reasons; no
  fabricated inputs and no false passes.
- Documentation explicitly **partial** with every gap listed; the PDF was still
  produced: `outputs/e2e-verification-20260923/irs_floating_leg_test_case_report.pdf`.

**Regression suite**: 502 tests pass (`python -m pytest tests/`), including new
coverage in `tests/test_model_validation.py`, `tests/test_model_documentation.py`
and the analysis-job orchestration test in `tests/test_workflow_service.py`
(complete catalogue execution, Excel comparison and failure reporting, blocked
tests carrying the real gap, the presumed-identity review gate, complete and
partial documentation, rendered report content, and job/stage/PDF recording).

## Scope and verification

Use isolated test stores/artifact directories; preserve the user's operational SQLite and graph data when testing. Numerical approval remains distinct from successful execution and document completeness. Never invent a missing convention or benchmark. Audit every requirement before marking the goal complete.

# Extensibility + exception-handling hardening (2026-09-23, second pass)

All six phases of the approved plan are implemented and verified (suite: 541 tests).

1. **Family dispatch, fail-closed** - `family` on each `ADAPTERS` entry dispatches
   pricing (`FAMILY_PRICERS`), independent valuation (`METHODS`), scenarios
   (`SCENARIO_BUILDERS`), typed input checks, structured-path vocabulary
   (`STRUCTURED_PATHS`, also generated into the inference prompt), documentation
   content (`FAMILY_CONTENT`) and report template (`FAMILY_TEMPLATES`). Unknown
   family = named coverage gap, never another family's mathematics.
2. **Result integrity** - environment faults (`ExcelUnavailable`) blocked, never
   "failed"; static circular-reference detection + Excel iteration guard;
   `VALIDATOR_VERSION` in the inference cache key (poisoned records unreachable,
   per-key provider locks); pricing timeouts/garbage/NaN fail per-slot.
3. **Lifecycle and races** - `Store.transact` CAS (terminal jobs cannot be
   resurrected); worker stderr logs; Excel PID sidecar + watchdog + hardened
   Quit + startup sweep; cleanup failure is a warning, not a fake failure.
4. **Upload/API surface** - corrupt/encrypted xlsx = clear 422 + artifact removed;
   extended deny-list (ActiveX/customUI/queryTables) + passive-content findings;
   `MissingRecord` 404 vs `need()` 422 vs honest 500; deferred inference
   (state `inferring`, agent off the HTTP thread); concurrent-analyse guard.
5. **Store/PDF/truncation** - WAL mode; PDF export failure never fails a finished
   analysis (job carries `pdf_error`); atomic PDF writes; GET /pdf serves the
   immutable artifact; truncated provenance traces are recorded findings.
6. **Enrichment + proof product** - `cds_hazard_rate` (family
   `credit_default_swap`, documentation-only) registered; knowledge card
   researched for $8.20 (equations/methodology/assumptions/limitations/sources
   complete, cross-examined citations); `card_content` flows complete card
   fields into documentation marked `researched` with citations and a printed
   disclaimer; `card_label` lets the adapter find its canonical-named card.
   README gained the "Adding a model family" checklist.

Acceptance run (isolated store): `outputs/cds-hazard-20260923/cds_hazard_test_case.xlsx`
uploaded with real inference -> **identified** as `cds_hazard_rate`, structured
mappings rejected fail-closed with the family named, missing curve inputs honestly
blocked all 15 numerical tests, documentation `researched` with citations, 19-page
PDF: `outputs/e2e-verification-20260923/cds_hazard_test_case_report.pdf`. The
complete-IRS path re-verified after the refactor (45/45 passed, deferred upload,
PDF clean). The researched CDS card lives in `models_draft.ttl` (Draft, NeedsReview).
