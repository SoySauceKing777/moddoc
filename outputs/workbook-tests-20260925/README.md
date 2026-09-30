# Workbook test set — 2026-09-25

Formula-based workbooks used to test model identification, documentation,
validation and pricing. **None of them names its model.** Each has to be
identified from its formulas, inputs and outputs.

## How to run one

1. Start the workbench (`python workbench_server.py`) and open
   <http://127.0.0.1:8765/quant_model_view.html>.
2. Open **Reports** and drop a workbook onto the upload box.
3. Wait for the identification agent to finish (about 20–60 seconds). The
   submission then shows the model it chose and whether that identity is
   *established* or *presumed*.
4. Click **Generate documentation and validation PDF**. If the identity is
   *presumed*, fill in the reviewer name first, or the numerical tests stay
   blocked.

Each identification sends the workbook's cells to Claude and costs roughly
$0.04–0.15. Uploading the same file again reuses the saved decision and
costs nothing.

## base-valuation/

These are the two base-valuation cases. Both passed every test.

| File | What it is | Expected result |
|---|---|---|
| `01_equity_call.xlsx` | Black-Scholes call using Hull's textbook example (S=42, K=40, r=10%, σ=20%, T=0.5). Labels are "Underlying", "Exercise", "Vol p.a.", "Rate (cc)", "Carry". | Established Black-Scholes-Merton. Value **4.759422** in QuantLib, Excel and the independent check. Hull publishes 4.76. 9/9 tests pass. |
| `02_vanilla_contract.xlsx` | A pay-fixed / receive-floating ZAR swap with 8 quarterly periods. All swap and leg names were replaced by "Contract", "Leg A" and "Leg B". | Established fixed/floating swap. All 38 trade fields are extracted. NPV **93,416.766822 ZAR** (receive minus pay). 45/45 tests pass. |
| `03_futures_option_tree.xlsx` | The listed-futures option an independent validation report prices in Murex (deal 24789173: F 61.774, K 69, σ 30%, 19-Oct-2018 to 20-Dec-2018). A thirty-step binomial tree on the futures price, one option value per node, early exercise at every node, Black-76 in place of the last step, futures-style (undiscounted) premium. Named ranges `FUT`, `STRK`, `VOLX`, `PUP`, `DFS`, `PHI`, `AMER`, `SMOOTH`. | Established CRR binomial option on futures (`crr_american_futures`); all 13 inputs including exercise style, premium style and terminal smoothing are mapped. Value **0.8187416759** (Murex 0.8189; Black-76 0.8178) in the framework lattice, the independent lattice and Excel. 31/31 tests pass, including put-call parity, American ≥ European, futures-style early exercise, step convergence (30/60/120 steps against Black-76) and the QuantLib `BinomialVanillaEngine` cross-check (0.83016: QuantLib's own CRR has no terminal smoothing). Built by `samples/build_futures_tree_workbook.py`. |

## ambiguity-stress/

Each file tests a different way a model can be hard to recognise.

| File | The difficulty | Expected result |
|---|---|---|
| `01_equity_two_sheets_named_ranges.xlsx` | Black-Scholes split across two sheets. The formulas use named ranges (`SPOT0`, `STRK`, `SIGMA`, `RF`, `DY`) and the labels are terse. | Established Black-Scholes-Merton, **22.611384**. 9/9 pass. |
| `02_two_currency_put.xlsx` | An FX put priced with domestic and foreign rates rather than discount factors. It settles two days after expiry. | Established Garman-Kohlhagen, **0.645141**. Expected to pass 9/9. \* |
| `03_forward_put_stored_df.xlsx` | Black-76 on a forward, with a stored discount factor. The option type is written `Put`. | Established Black-76, **6.098504**. 9/9 pass. |
| `04_put_by_parity.xlsx` | A call is computed first, the put is derived from it by put-call parity, and the result is selected with `IF(...)`. | Established Black-Scholes-Merton. The value used is the put, **4.685891**. Expected to pass 9/9. \* |
| `05_single_coupon_stream_incomplete.xlsx` | One discounted fixed-coupon stream. The sheet looks like a swap, but the other leg's terms say "Not supplied". | Identified as a single fixed leg, **not** a swap. Numerical tests are blocked, listing each missing term. |
| `06_normal_model_unsupported.xlsx` | A Bachelier (normal-volatility) option. | Named as *unsupported*. No price is produced and nothing is forced onto a lognormal model. |
| `07_digital_unsupported.xlsx` | A cash-or-nothing digital. It shares the d2 term with Black-Scholes. | Named as *unsupported*; no price is produced by any hand-written adapter. On 2026-09-25 the **pricer-search agent** proposed a recipe for it (`CashOrNothingPayoff` + `AnalyticEuropeanEngine`, finite-difference cross-check, `call` fixed as a literal, one attempt, $0.09); a reviewer approved it as `black_scholes_cash_digital`, and after a server restart the same workbook is identified as *established* and priced at **4.400141** (cross-check 4.400070). Independent repricing stays blocked (a recipe has no pure-Python method) and the workbook stores no unit/quotation cells, so those two tests block honestly. |
| `08_equity_with_formula_error.xlsx` | Looks like standard Black-Scholes, but the formula computes `d2 = d1 + σ√T` instead of `d1 − σ√T`. | Established Black-Scholes-Merton. QuantLib gives **10.450584**, Excel gives **−3.743911**, and `workbook_recalculation` **fails**. The PDF reports the failure. |
| `09_case_table_with_wrong_values.xlsx` | Six trades in a table, each with the developer's claimed value. Two claims are wrong: T-005 by 0.17% and T-006 by 6.5%. | *Presumed* Black-Scholes. Since 2026-09-26 the documentation-and-validation run handles case tables: the full catalogue runs on the first trade and every trade becomes its own test. The four correct rows pass; row 13 fails as a *material* difference and row 14 as *severe*, each against the precision its claim is written to. |
| `10_excel_refuses_to_open.xlsx` | Same as 01, except it uses the named ranges `R` and `Q`. Excel reserves `R` as a name, so Excel will not open the file. | Identified correctly, but `workbook_recalculation` **fails** with "Excel could not open the submitted workbook … save a clean copy". This is reported as a workbook fault, not an environment fault. |

\* 02 and 04 were run before the final fixes to output-quote mapping and
option-type spelling, and at that point reached 8/9. The same fixes took 01
and 03 to 9/9, so 9/9 is expected for these two as well.

## Checking against an external figure or a case table

The Reports tab compares three sources: QuantLib, the independent
calculation, and a fresh Excel recalculation of the workbook. Comparing
against an outside figure, such as Hull's 4.76 or the developer's own
case-table values, uses the workflow API instead. The steps are to bind the
submission to a model, save a benchmark with the reference value and a
tolerance approved by a named reviewer, and start a job. See
`samples/run_submission.py` for a worked script.

## Where each file came from

- `02_vanilla_contract.xlsx` is `outputs/irs-complete-20260923/complete_floating_irs.xlsx`
  with its naming labels replaced. Formulas and data are unchanged.
- `05_...` is `outputs/irs-ambiguous-20260923/cashflow_inputs_outputs.xlsx`.
- `09_...` is `samples/unlabelled_cases.xlsx`.
- All the others were generated for this test.
