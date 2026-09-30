# Primary-objectives set — 2026-09-28

Twenty workbooks aimed at the two families the framework exists for: interest
rate swaps and Black-Scholes options. None names its model. Twelve should
price and reconcile three ways (QuantLib, the independent arithmetic, a native
Excel recalculation); eight hide something the framework must refuse rather
than guess. Rebuild with `python samples\build_stress_workbooks_4.py`; run
with `python samples\run_workbook_set.py outputs\workbook-tests-20260925\primary-objectives-4`
(the workbench server must not be running: the runner drives the same store
in-process). `expected.json` carries, for every swap, the value the framework
and the independent arithmetic agreed on while the set was built.

## Result

| | Run 1 | After the scenario fix |
|---|---|---|
| Model identified correctly | 20/20 | **20/20** |
| Priced, or refused, exactly as it should be | 20/20 | **20/20** |
| No test failed except where the workbook itself breaks | 19/20 | **20/20** |
| Framework value equal to the expected value (1e-6 relative) | 11/11 | **11/11** |
| Agent spend | $2.27 | $0 (decisions cached) |

Every priced workbook agrees with its own native Excel recalculation and with
the independent arithmetic to the 1e-6 policy, on values from 0.84 (an FX
premium) to 1.88 million (the JPY swap) and across 120 coupons on the 30-year
swap.

The indexed-coupon change (fault 1 below) touches every floating leg, so all
twelve swap and leg workbooks of the earlier sets were rerun afterwards
(`regression-swaps.log`, identifications cached, $0): 12/12 reproduce their
documented values exactly — the vanilla contract 93,416.766822, the ten-year
swap 60,356.376939, the basis swap 24,435.321913 — with k47 and k48 failing
where their workbooks are wrong, as before. The unit-test suite is 804/804.

## Three framework faults found while building and running the set

**1. Floating coupons ending on a weekend were projected to the payment
date (`pricing_engine.py`).** QuantLib's default "at par" coupon projects the
index to the *next fixing's value date*, which is the rolled payment date when
an accrual period ends on a weekend or holiday. On the EUR swap the last
period ends on Saturday 20 Jan 2029 and pays Monday: QuantLib projected 186
days of forward against 184 days of accrual, 10.31 more on that coupon than
the workbook or the independent arithmetic, which both project over the
accrual period. The worker now uses indexed coupons (`ql.IborCoupon.createIndexedCoupons()`),
whose index period is the accrual period for a regular schedule. Every
earlier set used `NullCalendar`, so this never showed.
Test: `test_a_floating_period_ending_on_a_weekend_projects_over_its_accrual_period`.

**2. The `missing_fixing` boundary test failed on any forward-starting swap
(`model_validation.py`).** The scenario replaces the floating schedule with
one coupon from 30 days before to 60 days after valuation and deletes the
fixings, expecting a refusal. On a swap that settles six months out that
coupon paid before settlement, was excluded as matured, needed no fixing and
priced: a boundary test failed for the wrong reason (s03 in run 1). The
scenario now pins its settlement date to the valuation date.
Test: `test_the_missing_fixing_scenario_is_live_on_a_forward_starting_swap`.

**3. Swaps were limited to ZAR, EUR, USD and GBP.** The currency only names
the index; the pricer now accepts the 28 currencies QuantLib 1.43 defines
(`pricing_engine.SWAP_CURRENCIES`). s09 prices a JPY swap.

## What each file tested

### Swaps

| File | What it is | Outcome |
|---|---|---|
| s01 | EUR 3y payer, annual 30/360 fixed against semi-annual Act/360 EURIBOR 6M, TARGET, modified following; last period ends on a Saturday | Established; **30,777.278141** three ways (fault 1 fixed) |
| s02 | USD 3y receiver, quarterly Act/360, OIS discounting against a separate term-SOFR projection, US calendar | Established; −23,693.212369 three ways |
| s03 | ZAR 2y swap starting six months forward | Established; −216,854.094423; `missing_fixing` failed in run 1 (fault 2), clean after the fix |
| s04 | ZAR 5y swap traded in 2024: eight matured coupons, the current coupon on a historical JIBAR fixing | Established; 400,456.240641 three ways |
| s05 | GBP 30y payer, semi-annual, 60 periods per leg | Established; 538,334.556071 three ways; identification $0.20 |
| s06 | EUR receiver under negative rates, floating leg at EURIBOR + 35bp, 30/360 fixed | Established; 40,696.827645 three ways |
| s07 | ZAR swap with a one-month first stub | Established and priced (−23,855.05), but the Excel recalculation **fails** and the independent check blocks: the framework projects the 3M index over the one-month stub. A correct workbook is reported as disagreeing — see gaps |
| s08 | Curves stored as zero rates; the discount factors are `EXP(-r·t)` formulas | Established; pricing blocked (the factors are formulas, not stored values) |
| s09 | JPY 3y receiver, Act/365 fixed against Act/360 TIBOR 6M | Established; −1,879,812.117995 three ways (fault 3 fixed) |
| s11 | ZAR OIS: annual fixed against daily-compounded ZARONIA in arrears | Named "Fixed-vs-compounded-overnight-rate swap (OIS on ZARONIA)", *unsupported*; nothing forced onto a term-index adapter |

### Options

| File | What it is | Outcome |
|---|---|---|
| b01 | Volatility looked up from a strike × tenor surface with INDEX/MATCH | BSM; blocked, volatility unmapped (a formula) |
| b02 | Hull's example with T = 0.5 stored in years and no dates | BSM; blocked, no expiry or valuation date to map |
| b03 | Delta, gamma, vega, theta and rho computed beside the price | BSM; 11.529667 three ways, the price chosen as the output |
| b04 | Put 40% out of the money with ten days left | BSM; reconciles at −4.45e-15 (see gaps: a negative zero premium) |
| b05 | Ten years at 80% volatility | BSM; 59.709184 three ways |
| b07 | Rate stored with annual compounding and converted with `LN(1+r)` in the sheet | BSM; blocked, the annual rate correctly left unmapped |
| b09 | Book of eight calls and puts, each with its own expiry, rate and dividend, with declared values | BSM; every case held to its declared value; representative case 113.526975 three ways |
| b10 | USDZAR call with stored discount factors to a delivery date two days after expiry, Actual/360 | Garman-Kohlhagen; 0.836734 three ways |
| b12 | Actual/Actual (`YEARFRAC` basis 1) | BSM; blocked, day count refused rather than read as Actual/365 |
| b14 | Discrete cash dividend escrowed out of the spot | Named, *unsupported*: the spot the formula prices is derived |

## Gaps the refusals point at

Each of these is common in practice and today ends in a blocked or misleading
report. In rough order of how often a desk will hit them:

1. **Zero-rate curves (s08).** Most desks store zero rates, not discount
   factors. A `zero_rates` curve type (continuous, with the curve day count)
   would price these; the interpolation would still have to be stated.
2. **Overnight-compounded legs (s11).** OIS on SOFR, SONIA, ZARONIA is now
   the standard swap. Needs an overnight index and `OvernightLeg` in the
   pricer, and compounding arithmetic in the independent valuation.
3. **Stub periods (s07).** The framework's index period is always the index
   tenor from the accrual start. A stub needs the period's own index dates
   (or an interpolated stub rate) so the workbook's projection can be
   reproduced instead of failed.
4. **Term stored in years (b02).** Textbook and many desk sheets store T
   directly. Accepting `time_to_expiry` as an alternative to the two dates
   would price them.
5. **Actual/Actual (b12)** and a **volatility surface (b01)**: a fourth day
   count, and a way to map a looked-up input as the value the lookup gives.
6. **Negative zero (b04).** QuantLib returns −4.45e-15 for a worthless put;
   the report prints a negative premium. Clamping values within 1e-12 of zero
   to 0 would read correctly without changing any test.

## Where each file came from

All twenty are generated by `samples/build_stress_workbooks_4.py`. The swaps
share one layout (Trade, Schedule, Curves, Holidays, Fixings and one
cash-flow sheet per leg) with payment dates rolled by `WORKDAY` over a
holiday list taken from QuantLib's calendar, and discount factors
interpolated log-linearly at the rolled date. The options reuse the layouts
of the earlier stress sets.
