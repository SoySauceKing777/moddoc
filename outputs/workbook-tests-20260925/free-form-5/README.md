# Free-form set — 2026-10-06

Thirty workbooks built to answer one question: **must an Excel submission
follow a normalised layout and vocabulary, or can its form vary?** The set
covers only the two families the framework exists for, Black-Scholes and
interest rate swaps.

Each family prices **one trade**, written out in many forms. Form is the
only thing that changes, so every workbook in a family should give the same
number. A workbook that is refused, or that prices to a different value,
shows a form the framework cannot accept as it stands.

Rebuild with `python samples\build_stress_workbooks_5.py --verify`.

## The two trades

| Family | Trade | Value every workbook should give |
|---|---|---|
| Options (`b..`) | ZAR call, spot 48.30, strike 50, volatility 27%, rate 7.1% continuous, dividend yield 2.5%, Actual/365, 2 Jan 2026 to 18 Sep 2026 | **4.254237068548** (b23 differs: **4.727569096660**, see below) |
| Swaps (`s..`) | ZAR 2-year payer swap, R100m, 7.40% fixed against JIBAR 3M, quarterly Actual/365 on both legs, South African calendar, modified following, 14 Apr 2026 to 14 Apr 2028, valued 10 Apr 2026 | **−23,150.546378 ZAR** (receive minus pay) |

The swap's last period ends on Good Friday, 14 April 2028. Modified
following on the South African calendar pays it on Tuesday 18 April, because
Family Day is the Monday. If the calendar is misread as having no holidays,
the NPV moves by 2.14 ZAR, far outside the 1e-6 tolerance. A misread shows up
as a wrong value, not a near miss. (TARGET and UK calendars also close over
Easter, so they would not be caught here.)

## How the set is built

Every workbook changes one thing against its family's control. The changes
fall into four tiers:

| Tier | What changes | Files |
|---|---|---|
| control | Nothing: the framework's own layout and vocabulary, as sets 1–4 use it | b00, s00 |
| layout | Where things sit. Every fact is still stated, in the framework's terms | b01–b05, s01–s05 |
| vocabulary | The control's layout, with one fact written the way a desk writes it | b10–b13, s10–s15 |
| implicit | The control's layout, with one fact left to the formulas or not stated | b20–b23, s20–s23 |

Two checks were run while building, so a failure in a run comes from how the
framework reads the form, not from a broken workbook:

- **Excel.** `--verify` opens every workbook in Excel with macros disabled,
  recalculates it and reads its answer. All 30 match their expected value:
  the options to 4e-15 and the swaps to 3e-8 ZAR.
- **The framework's own inspection** (`inspect_workbook`, no agent call).
  No workbook is blocked, has evidence truncated or calls an unsupported
  function. The one-row deal ticket (b01) is not mistaken for a case table.

The swap's expected value is reconciled at build time between the QuantLib
worker and the independent arithmetic, as in set 4. The option's is
reconciled between QuantLib and a closed form.

## How to run it

The workbench server must be stopped first, because the runner uses the same
store in-process. Then run:

    python samples\run_workbook_set.py outputs\workbook-tests-20260925\free-form-5
    python samples\run_workbook_set.py outputs\workbook-tests-20260925\free-form-5 --only b   # options only
    python samples\run_workbook_set.py outputs\workbook-tests-20260925\free-form-5 --only s0  # swap control and layouts

Every workbook is new, so each needs a fresh identification. Based on earlier
sets (20 workbooks took about 25 minutes and cost $2.3), expect roughly 40
minutes and $3–4. Swaps cost more to identify than options. A rerun of an
unchanged workbook reuses its cached decision and costs nothing.

## How to read the result

`expected.json` assumes form can vary. Every workbook is expected to price
(`priced: true`), pass cleanly (`clean: true`) and give its family's value.
Each entry also records its `tier` and `dimension`. A `BAD` result means:

| Outcome | What it means for the submission standard |
|---|---|
| A control is `BAD` | Stop. The trade or the framework is broken, so nothing else in the set can be read. |
| A layout workbook prices | That aspect of layout can vary. No template is needed for it. |
| A layout workbook is refused | That aspect of layout must be fixed by a template, or the framework must learn to read it. |
| A vocabulary or implicit workbook is refused | This is a safe failure. Either the submission standard fixes it (a controlled list of terms, a minimum set of stated facts), or the framework is extended (aliases such as ACT/365F → Actual365Fixed, or conventions inferred from formulas and confirmed by a reviewer). |
| Any workbook prices to the **wrong value** | This is an unsafe failure, and it outranks every refusal. Fix it before any free-form submission is admitted. |

## The workbooks

### Options

| File | Tier | What changes against b00 |
|---|---|---|
| b00_control | control | Inputs down A:B, workings beside them, `Actual365Fixed`, `call`, a Quoted/Unit/Position block |
| b01_ticket_row | layout | Every input and working on one row under a header row, like a deal ticket |
| b02_cover_and_three_sheets | layout | A cover sheet with a change log, then Inputs, Calc and Results sheets. The answer is a link on Results |
| b03_values_left_of_labels | layout | Values sit left of their labels, inputs are split into Contract and Market data blocks under merged headers, and the calculation sits above the inputs |
| b04_one_formula_named_ranges | layout | The whole price in one formula on named ranges, with no d1, d2 or term cells |
| b05_display_formatting | layout | Percent, date and currency formats, fills, borders and cell notes. Stored values are unchanged |
| b10_desk_shorthand_labels | vocabulary | Labels in desk shorthand (Und px, K, Vol, r (cc), q, C/P, DCB). Values are unchanged |
| b11_day_count_written_act365 | vocabulary | Day count written `ACT/365F` |
| b12_call_put_flag | vocabulary | Option type written `C`, with the value formula branching on it |
| b13_percent_points | vocabulary | Volatility, rate and yield stored as 27, 7.1 and 2.5, labelled (%), and divided by 100 in the formulas |
| b20_day_count_only_in_formula | implicit | No day-count cell. Actual/365 appears only as the `/365` in the term formula |
| b21_no_currency_or_quote_cells | implicit | No currency, quotation basis, unit or position cells |
| b22_constants_inside_formula | implicit | Strike 50 and dividend yield 2.5% typed into the formulas, with no cells for them |
| b23_no_dividend_term | implicit | A textbook formula with no dividend term and no dividend cell. The yield is implicitly zero, which makes this a different trade, held to its own value (q = 0) |

### Swaps

| File | Tier | What changes against s00 |
|---|---|---|
| s00_control | control | Set 4's layout: Trade, Schedule, Curves, Holidays and one cash-flow sheet per leg, all in framework vocabulary |
| s01_single_sheet_side_by_side | layout | Everything on one sheet: terms, curve, holidays and schedule across the top, the two legs' cash flows side by side below |
| s02_transposed_timeline | layout | Periods run across columns and fields down rows. The schedule is a row of dates |
| s03_leg_terms_as_rows | layout | Leg terms in a table with one row per leg and one column per field |
| s04_lookup_interpolation | layout | Discount factors and forwards found by INDEX/MATCH lookups into the curve, not fixed references |
| s05_start_end_columns_only | layout | No schedule list. Each cash-flow table stores its own Start and End dates |
| s10_day_count_written_act365 | vocabulary | Leg and curve day counts written `ACT/365F` |
| s11_calendar_and_roll_with_spaces | vocabulary | `South Africa` and `Modified Following`: each is the framework name with one space added |
| s12_direction_stated_once | vocabulary | Direction stated once for the swap (`Payer: pay fixed, receive 3M JIBAR`), not pay/receive on each leg |
| s13_rate_in_percent_spread_in_bp | vocabulary | Fixed rate stored as 7.40 (%), spread as 0 (bp). The formulas divide by 100 and 10,000 |
| s14_notional_in_millions | vocabulary | Notional stored as 100, labelled ZAR m. The formulas multiply by 1,000,000 |
| s15_index_terms_in_desk_words | vocabulary | Index `3M JIBAR`, tenor `3 months`, fixing lag `T+0` |
| s20_curve_without_conventions | implicit | The curve sheet holds only dates and discount factors: no curve type, day count or interpolation cells. Log-linear interpolation is in the formulas |
| s21_leg_conventions_only_in_formulas | implicit | No leg day-count, calendar or payment-convention cells. The `/365`, a sheet named `ZA public holidays` and the WORKDAY roll carry them |
| s22_floating_defaults_unstated | implicit | The floating leg states only its index and tenor: no spread, gearing, fixing days, index convention, end-of-month or fixings cells |
| s23_no_settlement_or_quote_cells | implicit | No settlement date, include-flows flag, unit, quotation basis or sign-convention cells |

## What the current code predicts

**These are predictions from reading the validators, not results.** The run
decides. Several depend on what the identification agent does, especially
in the layout tier.

| Tier | Predicted | Why |
|---|---|---|
| layout | Price, except **s05** | The agent maps cells by meaning, and earlier sets priced labels in merged cells (k32), no labels at all (k33), a hidden calculation sheet (k31) and sheet names with an apostrophe (k41). s05 has no list of n+1 accrual dates anywhere, while a swap's schedule must be mapped as one row or column of dates. A table of Start and End columns cannot supply that |
| b10 labels | Price | Labels are read by the agent, not matched against a fixed list |
| b11, s10 `ACT/365F` | Refused | `DAY_COUNTS` accepts only `Actual365Fixed`, `Actual360` and `Thirty360BondBasis`, spelled exactly |
| s11 a space added | Refused | `CALENDARS` and `CONVENTIONS` are matched exactly as well |
| b12 `C` | Refused | The option type must be `call` or `put` (case is ignored, abbreviations are not accepted) |
| b13, s13 percentages | Refused | The guard refuses a rate above 100% or a volatility above 500% as "looks like a percentage" and never rescales it (set 1, k02) |
| s12 direction once | Refused | `payer` is per leg and must be a cell reading pay/receive or true/false |
| **s14 notional in millions** | **At risk of a wrong value** | Nothing guards notional scale. If 100 is mapped as the notional, QuantLib prices −0.023 ZAR. The Excel recalculation should then fail, which makes this the workbook to watch |
| s15 desk index terms | Refused | The tenor must match `3M` and the fixing days must be an integer. The index name itself is free text |
| b20 | Refused | Day count is required, and Actual/N is inferred from `/365` only for FX options with a labelled basis cell (`infer_fx_conventions`) |
| b21 | Refused | Currency is required for every adapter (`COMMON`), even though it does not change an option's value |
| b22, b23 | Refused | Only stored cells are mapped, and the agent may not supply a literal: a strike inside a formula, or a zero yield that has no cell |
| s20 | Refused | A curve needs its day count and `log_linear_discount` stated |
| s21 | Refused | Day count, calendar and payment convention are required on each leg |
| s22 | Refused | Spread, gearing, an integer fixing lag and an explicit fixings object (`{}`) are required |
| s23 | Refused | A settlement date and the include-flows Boolean are required. Missing unit, basis and sign cells alone would only block the Excel cross-check |

If these hold, **where things sit can vary, but how they are written and
whether they are stated cannot**. s05 would be the one exception on layout:
a swap must carry its accrual schedule as one list. Of the 30 workbooks, only
s14 should be able to produce a wrong number.

## Earlier evidence on the same question

| Set | Workbook | Form | Outcome |
|---|---|---|---|
| knowledge-base-stress | k02 | Rates and volatility in percent | Mispriced at 36.99 in round 1, before the percent guard was added. Refused since |
| knowledge-base-stress | k17 | Valuation date stored as an Excel serial number | Refused |
| knowledge-base-stress-2 | k31 / k32 / k33 / k41 | Hidden calculation sheet / merged labels / defined names only / apostrophe in sheet names | Priced, 9/9 |
| knowledge-base-stress-2 | k34 | Spot and strike stored as text, converted with VALUE() | Refused |
| primary-objectives-4 | s08 | Curve stored as zero rates | Refused |
| primary-objectives-4 | b02 / b07 / b12 / b01 | Term in years with no dates / annual-compounding rate / Act/Act / volatility from a surface | Refused |

## Result — run of 2026-10-07

32 minutes and $3.73 of agent spend, under the reviewer "Claude (test run for Tafara
Kanyemba)". Every prediction above held.

| Tier | Priced to the expected value | Refused | Wrong value |
|---|---|---|---|
| control | 2/2 | 0 | 0 |
| layout | 9/10 | s05 | 0 |
| vocabulary | 1/10 (b10) | 8 | **s14** |
| implicit | 0/8 | 8 | 0 |

**The model was identified correctly in all 30 workbooks**, and every
identity was *established*, whatever the form. Every refusal came later, at
input validation. So form does not prevent the framework from recognising the
model. What it prevents is mapping the inputs.

**The 12 workbooks that priced agree three ways.** QuantLib, the independent
arithmetic and Excel's own recalculation all give 4.254237068548 for the
option and −23,150.546378 for the swap. This includes the single-sheet swap,
the transposed timeline, legs as rows, INDEX/MATCH interpolation, the
one-formula option on named ranges, the deal-ticket row, values left of their
labels, a cover sheet with three linked sheets, formatting, and desk-shorthand
labels.

**Every refusal is precise and safe.** Each names the field and the values it
accepts, for example `legs[0].calendar: expected NullCalendar, SouthAfrica, …`
or `Missing input: dividend_yield`. A refusal is recorded as one failed
`input_completeness` test, which is why the runner shows `clean: false` on
refused workbooks. No mapping had to be rejected. In b13 and s13 the agent
left the percent values unmapped instead of guessing.

| File | Refused because |
|---|---|
| s05 | `legs[n].schedule: required`: Start and End columns are not a schedule |
| b11, s10 | The day count must be one of three exact names. `ACT/365F` is refused for the legs and both curves |
| s11 | `South Africa` and `Modified Following` are refused: one added space is enough |
| b12 | `option_type: expected call, put` |
| b13, s13 | Volatility, rate, yield, fixed rate and spread were left unmapped |
| s12 | `legs[n].payer` is required on each leg as a Boolean |
| s15 | The tenor `3 months` and the fixing lag `T+0` are refused. `3M JIBAR` itself was accepted as the index |
| b20 | `Missing input: day_count` |
| b21 | `Missing input: currency` |
| b22 | Strike and dividend yield are missing (they are literals inside the formulas) |
| b23 | `Missing input: dividend_yield`: an implied zero yield is not supplied |
| s20 | Curve day count and `log_linear_discount` are both required |
| s21 | Day count, calendar and payment convention are required on each leg |
| s22 | Spread, gearing, an integer fixing lag and `{}` fixings are required |
| s23 | Settlement date and the include-flows Boolean are required |

### The unsafe result: s14

With the notional stored as 100 and labelled `Notional (ZAR m)`, the agent
mapped 100 as the notional. Its explanation does not mention the label or
the `*1000000` in the cash-flow formulas. The framework priced
**−0.0231505 ZAR**. `base_valuation` passed, and `independent_repricing`
*passed*, because both sides read the same wrong input (the same failure mode
as k02's percent inputs). Only `workbook_recalculation` failed: Excel
−23,150.55 against −0.0232. The report's state is *failed* (44 passed,
1 failed).

That Excel check only runs when currency, unit, quotation basis and sign
convention are all mapped (`model_validation.py`, around line 507).
Otherwise it is *blocked*, not failed. A workbook that stores its notional in
millions **and** has no unit/basis/sign cells, which is a likely combination
in a free-form sheet (s23), would therefore price to a value a million times
too small with no failed test. This follows from reading the code; it has
not been run as a workbook.

### What it answers

- **Layout can vary.** Placement, sheet structure, orientation, labels,
  formula style and formatting made no difference. The one limit is that a
  swap must carry each leg's accrual dates as a single list.
- **Vocabulary cannot vary today.** Every closed-vocabulary field must be
  written in the framework's exact token: day count, calendar, roll
  convention, option type, tenor, fixing lag, and per-leg pay/receive. Rates
  must be decimals.
- **Stated content cannot vary today.** Every required field must be a stored
  cell, including conventional defaults: spread 0, gearing 1, no fixings, a
  zero dividend yield, a currency for an option, a settlement date, and the
  curve interpolation.
- **Scale is the one unsafe gap.** It is caught only by the Excel check, and
  only when the output-measure cells are present.
