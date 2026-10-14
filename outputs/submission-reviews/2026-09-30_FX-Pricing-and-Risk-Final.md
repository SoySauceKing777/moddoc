# Submission review — "FX Pricing and Risk - Final.xlsm"

| | |
|---|---|
| Uploaded | 2026-09-30 13:56 SAST, through the workbench Reports tab |
| Submission | `b3ccac771ab143a2b805c95dd9cd71ad` (workbook sha256 `da376204138f…`) |
| Auto-run report | `e34e5e15e0174f3dbb5d962e6fd21090` — **failed**: 15 blocked, 2 failed, 2 unassessed |
| State | `needs_review`, no model identified, nothing priced |

## The error

> Inference agent unavailable (ResultError: Claude Code returned an error result:
> **Reached maximum budget ($0.5)** (exit code: 1))

**Where:** the identification step, the first agent call after upload. It never
returned a decision, so no model was named, no cells were mapped and no pricer was
chosen.

**What it means:** the identification agent is capped at **$0.50 per workbook**
(`QM_INFERENCE_BUDGET_USD`, default 0.50, maximum 5). This workbook is too large to
read within that cap:

- 9 sheets covering **seven different products**: FX spot, forward, NDF, FX swap, two
  EUR/USD option sheets (one delta-quoted, one "adapted"), a ZAR/USD option sheet, a
  `Sheet1` that appears to be a copy of an option sheet, and a comparison sheet;
- 978 formulas, 60 named ranges and 2,129 cells of evidence, all sent to the agent
  (nothing was truncated).

The framework identifies **one model per submission**, so the agent was also being asked
to choose among seven products. A budget stop is not retried automatically (only
timeouts and contract faults are), and it was recorded in the agent-lessons ledger as a
`budget` fault.

**Consequence for the report:** because the upload flow starts the analysis
automatically, a report was produced anyway. It is not a validation of the model: with no
pricer selected, every numerical test is blocked, and `input_completeness` fails as
"Unsupported pricing adapter". Disregard report `e34e5e15…`.

## What the inspection found that would still block pricing

The deterministic inspection runs before the agent and completed normally. It found
two things that block pricing **even after a successful identification**:

### 1. `mthNormal(...)`, a VBA function, in 27 cells

The workbook carries a 22.5 KB VBA project, which is accepted and never executed.
Twenty-seven formulas call `mthNormal`, a function defined in that project (its
identifier table names `mthNormal`, `mx_mthNormal`, `IS2PI` — 1/√(2π) — `ExpK`, `x`
and `fy`), for example:

- `FX Option Delta EUR.USD!J18  =(mthNormal(d_1)-1)/CFDen*100` (put delta)
- `FX Option Delta EUR.USD!I31  =1/100*Strike*Td*EXP(-Rate*Td)*mthNormal(d_2)*FFNum` (rho)

With macros disabled Excel cannot evaluate them (`#NAME?`), and the framework
blocks any cell that calls a function it doesn't recognise. From how it is used — call
delta `mthNormal(d_1)`, put delta `mthNormal(d_1) − 1` — it is a hand-written
**standard normal CDF, N(x)**. The VBA source is compressed inside the project and was
not decompressed here, so that is a strong inference, not a reading of the code.

**It is only in the Greeks.** The premium does not use it: the call price in
`FX Option Delta EUR.USD!I7` is Garman-Kohlhagen with Excel's own
`NORM.DIST(d, 0, 1, TRUE)`, and the put in `J7` follows by put-call parity. The same
27-cell pattern repeats on `FX Option Adapt ZAR.USD` and `Sheet1`.

The framework currently blocks the **whole workbook** for a blocked cell anywhere,
whether or not the valuation depends on it.

### 2. SharePoint metadata counted as a blocker

The package contains `customXml/` parts: a SharePoint content-type schema, form-template
names and an empty `documentManagement` properties block. This is the metadata any
workbook saved from a SharePoint library carries; it contains no calculation and cannot
execute. The current rule nevertheless lists it under `blocked`
("inert under AutomationSecurity=3 but requires review"), and that alone fails
`workbook_structure` and blocks pricing.

## What to do

1. **Submit one product per workbook.** Save a copy containing only the option sheet to
   be validated (for example `FX Option Delta EUR.USD`, with the named ranges it uses)
   and submit that. This shrinks the evidence and removes the choice among seven
   products; it will very likely identify as Garman-Kohlhagen within the default budget.
2. **Or raise the identification budget** for large workbooks: set
   `QM_INFERENCE_BUDGET_USD=1.50` before starting the workbench, then use
   *Recheck with agent* on this submission. It will still name only one model.
3. **For the Greeks cells**, in the copy replace `mthNormal(x)` with
   `NORM.S.DIST(x,TRUE)` — only once the VBA confirms it is the plain standard normal
   CDF. A polynomial approximation of N(x) can differ from Excel's at around 1e-7, which
   would show in the Greeks, not the premium.

Framework changes that would let this workbook through as submitted:

- **Made 2026-10-05:** SharePoint `customXml` metadata is classified and recorded (test
  `custom_xml`), not a blocker. This workbook's three parts are recognised as a
  content-type schema, document properties and form templates.
- **Made 2026-10-05:** a cell calling a function the framework cannot evaluate blocks only
  where a mapped output reads it (`scope_unsupported`, failing closed when the trace is
  incomplete). Traced against this workbook's identification - value `I7`, delta `I18`,
  gamma `I23`, vega `I26` on `FX Option Delta EUR.USD` - none of the 27 `mthNormal` cells
  is read, so all 27 are set aside as findings and nothing blocks on them. Use *Re-check
  with the current rules* on the run to apply this.
- **Not made:** record the spend of an identification that stopped on its budget (the
  attempt's cost is still not kept).

What still stands between this workbook and a priced validation is the presumed identity's
input mapping, not its package: day count, the two discount factors (the rates are
derived from capitalisation factors), option type, and a volatility stored as a percentage.
