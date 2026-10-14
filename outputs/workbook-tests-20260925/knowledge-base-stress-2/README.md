# Knowledge-base stress set 2 — 2026-09-25

Twenty-one workbooks and four files that must be refused, run through the live
workbench strictly on what the framework already knows (registered adapters,
the approved digital recipe, the researched cards; no web research, no pricer
search), under the six approved identification lessons. `expected.json` says
what a correct run looks like. Rebuild with
`python samples\build_stress_workbooks_2.py`.

## Result

| | |
|---|---|
| Files refused at upload, with the right reason | **4/4** |
| Model identified correctly | **21/21** |
| Priced, or refused, exactly as it should be | **21/21** |
| Tests passed, or failed only where the workbook itself breaks | **21/21** |
| Agent spend | $1.49 |

Every priced workbook agrees with its own native Excel recalculation to machine
precision: at most 1.2e-9 absolute, on a 314,549 fixed leg whose payments roll
over weekends on the South African calendar and are discounted at interpolated
factors.

## What each file tested

| File | Difficulty | Outcome |
|---|---|---|
| k22 | FX put priced from continuous rates, delivery two days after expiry | Garman-Kohlhagen, 9/9 |
| k23 | Forward option with a stored discount factor and a payment date after expiry | Black-76, 9/9 |
| k24 | Actual/360 throughout | BSM, 9/9 |
| k25 | Legacy `NORMSDIST`, not an allowed function | Refused: workbook structure fails, numerics blocked |
| k26 | 100-step American futures put, futures-style, Black-76 smoothing (5,462 formulas) | CRR lattice, 31/31 |
| k27 | Amortising notional, a value per period | Fixed/floating swap, 37/37 |
| k28 | Payment dates roll Following over weekends (SouthAfrica), log-linear interpolated discounting | Fixed leg, 26 passed |
| k29 | Floating leg with gearing 0.5 and a 100bp spread | Floating leg, 31/31 |
| k30 | A coupon paid exactly on the settlement date, explicitly included | Fixed leg, 25 passed |
| k31 | Calculation on a hidden sheet | BSM, 9/9 |
| k32 | Labels in merged cells, values two columns across | BSM, 9/9 |
| k33 | No labels at all, only defined names | BSM, 9/9 |
| k34 | Spot and strike stored as text, converted with VALUE() | Refused: not numeric inputs |
| k35 | Titled as a swap, computes an option | BSM, 9/9 |
| k36 | Zero volatility | Framework prices the intrinsic value; the workbook's #DIV/0! is reported as a failed recalculation |
| k37 | Expiry on the valuation date | As k36 |
| k38 | Negative risk-free rate | BSM, 9/9 |
| k39 | One lattice step | Refused: at least two steps |
| k40 | Ten trades in a case table, with a live "Model value" column beside the declared values | See below |
| k41 | Sheet names with an apostrophe and brackets | BSM, 9/9 |
| u01 | A genuine macro-enabled workbook (`.xlsm` with a VBA project) | Refused at upload until 2026-09-30. Now accepted: BSM, 9.425153 three ways, the project recorded as an *unassessed* finding and a stated limitation, never executed. (The original fixture was `.xlsx` bytes renamed, which Excel itself refuses; rebuilt as a real package.) |
| u02–u04 | External link, array formula, corrupt file | Refused at upload with the reason named |
| u05 | Empty workbook | Named "unknown"; nothing crashes |

## The one framework fault found, and fixed

**k40.** The case-table detector took the workbook's live "Model value" formula
column for a second declared-output column, and refused every row as "declared
output is not a number". A result column of formulas is now recognised as the
workbook computing each case (`computed_columns`), not the developer's claim.
After the fix all ten trades bind as ready cases and price through the
case-table route, each agreeing with its declared value to the declared
figure's own six decimal places.

## Case tables in the documentation run (added 2026-09-26)

The documentation-and-validation analysis used to run on one set of inputs, so a
case table's per-case inputs blocked it. It now runs the full catalogue -
independent repricing, scenarios, and a native Excel recalculation written
through the representative row's own cells - on the first case that can run,
and makes every case its own test: the framework value against the declared
value, to the precision the claim is written to (never tighter than 1e-6), and
against the workbook's own computed value for that row, read for all rows in
one Excel pass. A row that cannot run is blocked on its own; an Excel error in
one row is that row's failure. k40 now completes 19/19 with all ten cases
passing; the first set's `09` catches both of its wrong claims.
