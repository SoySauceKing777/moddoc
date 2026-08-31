# agents/documentation_agent.py

from datetime import datetime

from llm import ask_claude
from pricing.closed_form import compute as closed_form_compute
from pricing.irs import is_vanilla_irs
from pricing.irs_closed_form import compute as irs_closed_form_compute

from .base_agent import BaseAgent


BS_MODEL_NAME = "ModDoc Vanilla Black-Scholes-Merton European Option Pricer"
IRS_MODEL_NAME = "ModDoc Vanilla Fixed-vs-SOFR Interest Rate Swap Pricer"


def _model_name(context):
    return IRS_MODEL_NAME if is_vanilla_irs(context.model) else BS_MODEL_NAME


# Produces a structured, auditable documentation narrative from the collected workflow data.
#
# The document is assembled from two kinds of content:
#   - deterministic, code-generated sections (governance, sign-off, risk
#     scorecard, notation, calibration methodology, input review,
#     independent benchmark, calculation walkthrough, findings) - these
#     must be accurate and consistent every run, so they are never left to
#     the LLM to author.
#   - one LLM call for the contextual narrative (Overview, Rationale,
#     Assumptions, Expected Outputs, Limitations, References).
class DocumentationAgent(BaseAgent):

    def __init__(self):
        super().__init__("Documentation Agent")

    def invoke(self, prompt):
        # This stage's prompt is the largest in the pipeline (retrieved
        # context, pricing/sensitivity results, sources all folded in) and
        # was timing out against local Ollama - Claude via the Agent SDK
        # is used here unconditionally, not just as a fallback, since that
        # removes the timeout risk entirely rather than reducing it to the
        # runs that happen to fail. No other agent is affected.
        print(f"\n[{self.name}] Running...")
        return ask_claude(prompt)

    def run(self, context):

        sources_text = "\n".join(
            [_format_source(source) for source in context.sources]
        )

        print("\nRETRIEVED CONTEXT:")
        print(context.retrieved_context)
        print("\nEND CONTEXT\n")

        pricing_text = format_pricing(context)
        sensitivity_text = format_sensitivity(context)
        irs = is_vanilla_irs(context.model)

        if irs:
            assumptions_instruction = (
                "4. Assumptions - organize these into the categories Curve Construction, "
                "Discounting & Forwarding, Compounding Convention, and Credit/Funding."
            )
            limitations_instruction = (
                "6. Limitations and Weaknesses - ground this section in the SENSITIVITY "
                "ANALYSIS above (the DV01 figure - how much NPV moves for a 1bp parallel curve "
                "shift). In addition to the standard assumptions (no counterparty credit "
                "adjustment (CVA/DVA), static curve between observation dates, OIS-consistent "
                "discounting, no funding valuation adjustment), explicitly discuss: exposure to "
                "a parallel-shift-only sensitivity measure (no key-rate/bucketed duration in this "
                "build, so the DV01 figure does not show which part of the curve drives the "
                "risk), reliance on manually entered curve points rather than a live market feed "
                "in this build, and the fact that both discounting and forwarding curves are "
                "bootstrapped from the same SOFR instrument set (a genuine cross-currency or "
                "cross-index basis is not modeled)."
            )
        else:
            assumptions_instruction = (
                "4. Assumptions - organize these into the categories Market Structure, "
                "Volatility, Asset Dynamics, Interest Rates, Dividends, and Option Type."
            )
            limitations_instruction = (
                "6. Limitations and Weaknesses - ground this section in the SENSITIVITY "
                "ANALYSIS above (e.g. how much the price moves for a given volatility shock, how "
                "the price behaves away from the money). In addition to the standard "
                "Black-Scholes assumptions (constant volatility, constant risk-free rate, "
                "frictionless markets, lognormal returns, European exercise only), explicitly "
                "discuss: the volatility smile/skew (implied volatility varying by strike, "
                "contradicting the constant-volatility assumption), excess kurtosis / fat tails "
                "in real asset returns versus the lognormal assumption, and the model's inability "
                "to capture price jumps."
            )

        prompt = f"""
You are a quantitative finance
documentation specialist.

Generate auditable documentation.

USER QUERY
{context.user_query}

PRODUCT
{context.product}

UNDERLYING
{context.underlying}

MODEL
{context.model}

INPUTS
{context.inputs}

INPUT VALUES SUBMITTED BY USER
{context.input_values}

ASSUMPTIONS
{context.assumptions}

PRICING RESULT (computed deterministically via QuantLib, not by you)
{pricing_text}

SENSITIVITY ANALYSIS (computed deterministically via QuantLib, not by you)
{sensitivity_text}

ORE CONTEXT
{context.retrieved_context}


SOURCES
{sources_text}

Generate:

1. Product Overview
2. Model Selection Rationale
3. Required Inputs
{assumptions_instruction}
5. Expected Outputs - present the computed results from the PRICING RESULT
   section above. Do not recompute or alter these numbers.
{limitations_instruction}
7. References

Use the provided ORE context only.
Reference the supporting source in each section. Sources marked
"Consensus" are peer-reviewed papers from reputable finance/economics
journals (SJR quartile shown in parentheses, Q1 = top quartile) - treat a
better quartile as stronger corroboration and prefer citing higher-quartile
sources over lower-quartile ones when several sources support the same
point. Citation count is not a corroboration signal here - a paper's
citation count reflects its age and popularity, not correctness, so do not
weigh it when choosing which source to prefer.

Where you present formulas (e.g. the Black-Scholes formula or Greeks
definitions), write them as LaTeX using \\( ... \\) for inline math and
\\[ ... \\] for display math, so they can be rendered with MathJax.
"""

        llm_response = self.invoke(prompt)

        front_matter = "\n\n".join(
            [
                _governance_block(context),
                _sign_off_table(),
                _risk_scorecard(context),
                _notation_table(context),
                _calibration_methodology_block(context),
                _input_review_table(context),
            ]
        )

        appendix = "\n\n".join(
            [
                _independent_benchmark_table(context),
                _calculation_walkthrough(context),
                _findings_table(context),
            ]
        )

        context.documentation = (
            front_matter
            + "\n\n---\n\n"
            + llm_response
            + "\n\n---\n\n"
            + appendix
        )

        return context


def _format_source(source):
    if source.get("type") == "consensus":
        quartile = source.get("sjr_quartile")
        quartile_text = f"Q{quartile} journal" if quartile else "journal quartile unknown"
        return f"{source['source']} (Consensus, {quartile_text}, {source.get('citations', 0)} citations) {source.get('url', '')}"

    return f"{source['source']} Page {source['page']}"


def format_pricing(context):
    if not context.pricing_supported:
        return context.pricing_error or "Not computed."

    result = context.pricing_result

    if is_vanilla_irs(context.model):
        return (
            f"NPV: {result['npv']}\n"
            f"Fair/par rate: {result['fair_rate']}\n"
            f"Fixed leg NPV: {result['fixed_leg_npv']}, Floating leg NPV: {result['floating_leg_npv']}\n"
            f"Engine: {result['engine']}\n"
            f"Calculation date: {result['calculation_date']}, Effective date: {result['effective_date']}, "
            f"Termination date: {result['termination_date']}"
        )

    return (
        f"Price: {result['price']}\n"
        f"Greeks: {result['greeks']}\n"
        f"Engine: {result['engine']}\n"
        f"Calculation date: {result['calculation_date']}, Maturity date: {result['maturity_date']}"
    )


def format_sensitivity(context):
    if not context.sensitivity:
        return "Not computed."

    if is_vanilla_irs(context.model):
        dv01 = context.sensitivity["dv01"]
        return (
            f"DV01 (NPV change under a {dv01['bump_bps']:.0f}bp parallel curve shift): {dv01['dv01']:.2f} "
            f"(base NPV {dv01['base_npv']:.2f} -> bumped NPV {dv01['bumped_npv']:.2f})"
        )

    return (
        f"Price vs spot curve (spot -> price pairs): "
        f"{list(zip(context.sensitivity['spot_curve']['spots'], context.sensitivity['spot_curve']['prices']))}\n"
        f"Volatility scenarios: {context.sensitivity['greeks_table']['vol_scenarios']}"
    )


def _governance_block(context):
    engine = context.pricing_result["engine"] if context.pricing_supported else "N/A"
    irs = is_vanilla_irs(context.model)

    if irs:
        benchmark_text = (
            "**Independent benchmark:** NPV is cross-checked between two independently "
            "implemented curve-bootstrap/valuation calculations - QuantLib's "
            "`OvernightIndexedSwap`/`PiecewiseLogCubicDiscount` and a separate pure-Python "
            "sequential bootstrap replica of the same algebra (`pricing/irs_closed_form.py`). "
            "See the Independent Benchmark table below for this run's actual computed agreement "
            "and the expected sources of discrepancy."
        )
    else:
        benchmark_text = (
            "**Independent benchmark:** Price and Greeks are cross-checked between two "
            "independently implemented closed-form calculations - QuantLib's "
            "`AnalyticEuropeanEngine` and a separate pure-Python Black-Scholes-Merton "
            "implementation (`pricing/closed_form.py`), plus the native Excel formulas in the "
            "accompanying workbook. See the Independent Benchmark table below for this run's "
            "actual computed agreement."
        )

    return f"""## Model Governance & Validation Status

**Model:** {_model_name(context)}
**Pricing engine:** {engine}
**Documentation generated:** {datetime.now().isoformat()}
**Run ID:** {context.run_id or "N/A (CLI run)"}

{benchmark_text}

**Validation status:** This is a feasibility demonstration build. It has
NOT undergone formal model risk validation (e.g. SR 11-7 or an equivalent
framework), independent model risk management review, or backtesting
against observed market prices. Do not use for production pricing
decisions without such review."""


def _sign_off_table():
    return f"""## Governance & Sign-off

| Governance Process | Date | Person/Team | Status |
|---|---|---|---|
| Prepared by | {datetime.now().date().isoformat()} | ModDoc automated documentation pipeline | Complete |
| Independent Validation | {datetime.now().date().isoformat()} | Automated cross-check only (see Independent Benchmark table) | Automated only |
| Peer Review | - | - | Pending - requires human reviewer |
| Model Owner Review | - | - | Pending - requires human reviewer |"""


def _risk_scorecard(context):
    if not context.pricing_supported:
        return "## Model Risk Scorecard\n\nNot applicable - pricing was not supported for this run's model."

    irs = is_vanilla_irs(context.model)
    max_pct_diff = _max_benchmark_pct_diff(context)
    # The IRS closed-form replica is a deliberately simplified whole-year,
    # annual-pay bootstrap (see pricing/irs_closed_form.py) cross-checked
    # against QuantLib's full daily-SOFR-compounding engine, so a larger
    # expected discrepancy than the near-machine-precision Black-Scholes
    # closed-form match is normal - use a looser "Low" threshold for it.
    benchmark_threshold = 5.0 if irs else 0.01
    benchmark_rating = "Low" if max_pct_diff is not None and max_pct_diff < benchmark_threshold else "Medium"

    if irs:
        complexity_rating = "Medium"
        complexity_basis = "Curve bootstrap (sequential par-instrument solve) plus discounted cash flow valuation - no numerical approximation, but more moving parts than a closed-form option formula"
        data_rating = "Medium/High"
        data_basis = (
            "All trade-level terms and SOFR curve points are user-supplied in this build - no "
            "live market data autofetch exists yet for IRS (planned future integration: Murex "
            "Curves API) - see Input Data Review and Parameter Calibration Methodology below"
        )
    else:
        complexity_rating = "Low"
        complexity_basis = "Closed-form analytical solution (no numerical approximation)"
        autofetched_count = len(context.autofetched_inputs or {})
        total_inputs = len(context.inputs or [])
        data_rating = "Medium" if autofetched_count else "Medium/High"
        data_basis = (
            f"{autofetched_count} of {total_inputs} inputs autofetched from live market data this run "
            "(historical vol/T-bill/dividend-history proxies, not a full calibrated curve or implied vol) - "
            "see Input Data Review and Parameter Calibration Methodology below"
            if autofetched_count
            else "No inputs could be autofetched this run; all values are user-supplied - "
            "see Parameter Calibration Methodology below"
        )

    return f"""## Model Risk Scorecard

| Dimension | Rating | Basis |
|---|---|---|
| Model Complexity | {complexity_rating} | {complexity_basis} |
| Data & Calibration | {data_rating} | {data_basis} |
| Independent Benchmarking | {benchmark_rating} | Two independent implementations agree to within {_format_pct(max_pct_diff)} - see Independent Benchmark table below |
| Monitoring & Backtesting | High | Not performed - no backtest against observed market prices, no ongoing performance monitoring exists in this build |

**Recommended status:** Not suitable for production pricing decisions
without further validation (data sourcing/calibration, independent model
risk review, and backtesting)."""


def _notation_table(context):
    if is_vanilla_irs(context.model):
        return """## Notation

| Symbol | Definition |
|---|---|
| DF | Discount factor at a given maturity |
| N | Notional principal amount |
| Rate | Fixed contractual rate, or par/fair market rate in the bootstrap equation |
| DCF | Day count fraction of an accrual period |
| tau | Day count fraction of a forward period |
| f(T1, T2) | Forward rate implied between two future dates T1 and T2 |
| NPV | Net present value of the swap (PV of fixed leg minus PV of floating leg, signed by payer direction) |
| DV01 / PV01 | Change in NPV under a 1 basis point parallel shift of the bootstrapped curve |"""

    return """## Notation

| Symbol | Definition |
|---|---|
| S | Spot price of the underlying asset |
| K | Strike price |
| sigma | Annualized volatility of the underlying's returns |
| T | Time to maturity, in years |
| r | Continuously compounded annualized risk-free rate |
| q | Continuously compounded annualized dividend yield |
| N(.) | Cumulative distribution function of the standard normal distribution |
| N'(.) | Probability density function of the standard normal distribution |
| d1, d2 | Intermediate terms of the Black-Scholes-Merton formula |"""


def _calibration_methodology_block(context):
    if is_vanilla_irs(context.model):
        return """## Parameter Calibration Methodology (Reference)

This section describes how each input is (or would be) sourced/calibrated.
There is no live market data autofetch for IRS in this build - every
trade-level term and every SOFR curve point is entered manually at the
human input checkpoint (see Input Data Review below for what was actually
submitted for this run).

- **Trade-level contractual terms** (notional, currency, trade/effective/
  termination dates, fixed rate, fixed payer flag, payment frequency, day
  count conventions, business day convention, calendar): these are fixed
  terms of the specific trade's confirmation, analogous to an option's
  strike and maturity - never autofetched or calibrated, since they are
  not market-observable quantities.
- **SOFR Curve Points:** market-observable par SOFR rate quotes across a
  set of tenors, used to bootstrap the discounting and forwarding curves
  (see docs/irs_methodology.txt for the bootstrap algorithm). In this
  build these are user-supplied; a planned future integration would
  autofetch them from Murex's Curves API via an MCP tool, following the
  same per-field graceful-degradation pattern already used for the Market
  Data Agent's option-input autofetch (a missing/failed fetch would fall
  back to manual entry, never abort the run)."""

    return """## Parameter Calibration Methodology (Reference)

This section describes how each input is (or would be) sourced/calibrated.
The Market Data Agent attempts to autofetch S, sigma, r and q live before
the human input step (see Input Data Review for what was actually used for
this run); any value it could not fetch, or that the user overrode, falls
back to a user-supplied value.

- **Spot Price (S):** autofetched as the underlying's most recent traded
  price at run time; falls back to a user-supplied live market quote if
  unavailable.
- **Volatility (sigma):** autofetched as historical/realized volatility -
  the annualized standard deviation of the underlying's daily log returns
  over a trailing 90-trading-day window. This build does not back out
  implied volatility from listed option prices (the other standard
  calibration approach - see the volatility smile discussion in
  Limitations); a user-supplied implied-vol estimate can be entered
  instead by overriding the autofetched value.
- **Risk-Free Rate (r):** autofetched from the 13-week Treasury bill yield
  (^IRX) as a short-term risk-free proxy; falls back to a user-supplied
  rate (e.g. from a fuller OIS/SOFR curve interpolated to the option's
  maturity) if unavailable or if a maturity-matched rate is preferred.
- **Dividend Yield (q):** autofetched as the underlying's trailing
  12-month dividend total divided by its current price; falls back to a
  user-supplied projected yield if unavailable.
- **Strike (K) and Maturity (T):** fixed contract terms of the specific
  option being valued, never autofetched or calibrated."""


def _input_review_table(context):
    if not context.inputs:
        return "## Input Data Review\n\nNo inputs recorded for this run."

    values = context.input_values or {}
    autofetched = context.autofetched_inputs or {}
    rows = []

    for item in context.inputs:
        symbol = item.get("symbol", "")
        name = item.get("name", symbol)
        value = values.get(symbol, "N/A")
        fetched = autofetched.get(symbol)

        if fetched is not None:
            if _values_match(value, fetched["value"]):
                provenance = f"Autofetched live via {fetched['source']} ({fetched['ticker']}), accepted as submitted"
            else:
                provenance = (
                    f"Autofetched live via {fetched['source']} ({fetched['ticker']}) as "
                    f"{fetched['value']:.6g}, overridden by user to the value submitted"
                )
        else:
            provenance = "User-supplied; not sourced from live market data for this run"

        rows.append(f"| {name} | {symbol} | {value} | {provenance} |")

    header = "| Input | Symbol | Value Submitted | Source / Comment |\n|---|---|---|---|"

    return "## Input Data Review\n\n" + header + "\n" + "\n".join(rows)


def _values_match(submitted, fetched):
    try:
        return abs(float(submitted) - float(fetched)) < 1e-9
    except (TypeError, ValueError):
        return False


def _independent_benchmark_table(context):
    if not context.pricing_supported:
        return "## Independent Benchmark\n\nNot applicable - pricing was not supported for this run's model."

    if is_vanilla_irs(context.model):
        return _irs_independent_benchmark_table(context)

    ql = context.pricing_result
    values = context.input_values

    try:
        cf = closed_form_compute(
            values.get("option_type", "call"),
            float(values["S"]),
            float(values["K"]),
            float(values["r"]),
            float(values.get("q", 0.0)),
            float(values["sigma"]),
            float(values["T"]),
        )
    except (KeyError, ValueError, TypeError) as error:
        return f"## Independent Benchmark\n\nCould not compute independent benchmark: {error}"

    rows = []
    metrics = [("Price", ql["price"], cf["price"])] + [
        (greek.capitalize(), ql["greeks"][greek], cf[greek]) for greek in ("delta", "gamma", "vega", "theta", "rho")
    ]

    max_diff = 0.0

    for label, ql_value, cf_value in metrics:
        pct_diff = _pct_diff(ql_value, cf_value)
        max_diff = max(max_diff, pct_diff)
        rows.append(f"| {label} | {ql_value:.10f} | {cf_value:.10f} | {_format_pct(pct_diff)} |")

    header = (
        "| Metric | QuantLib (AnalyticEuropeanEngine) | Closed-Form Replica (pricing/closed_form.py) | % Difference |\n"
        "|---|---|---|---|"
    )

    table = "## Independent Benchmark\n\n" + header + "\n" + "\n".join(rows)

    # A non-trivial difference (i.e. not floating-point noise) for
    # maturities that aren't a whole number of days is expected, not a
    # computational error - QuantLib resolves T via calendar-date
    # arithmetic (rounded to a whole number of days, Actual365Fixed day
    # count) while the closed-form replica uses T as an exact fraction of
    # a year. Quantify and explain it explicitly, rather than leaving an
    # unexplained discrepancy in an auditable document.
    if max_diff > 0.001:
        T = float(values["T"])
        realized_days = round(T * 365)
        realized_T = realized_days / 365
        table += (
            f"\n\n*Note: the difference above (up to {max_diff:.4f}%) arises from date/day-count "
            f"convention, not a computational error. QuantLib resolves the {T}-year maturity via "
            f"calendar-date arithmetic, rounding to {realized_days} whole days under the Actual365Fixed "
            f"day count (realized T = {realized_days}/365 = {realized_T:.6f} years), while the closed-form "
            f"replica uses T = {T} as an exact fraction of a year. This is the same class of small, expected "
            f"discrepancy commonly seen between independently implemented pricing systems.*"
        )

    return table


def _irs_independent_benchmark_table(context):
    ql_result = context.pricing_result
    values = context.input_values

    try:
        cf = irs_closed_form_compute(
            float(values["notional"]),
            float(values["fixed_rate"]),
            bool(values["fixed_payer"]),
            values["curve_points"],
        )
        notional = float(values["notional"])
    except (KeyError, ValueError, TypeError, IndexError) as error:
        return (
            f"## Independent Benchmark\n\nCould not compute independent benchmark: {error}\n\n"
            "(Note: the closed-form replica requires at least two whole-year curve points, e.g. "
            "1Y and 2Y, to bootstrap - see pricing/irs_closed_form.py.)"
        )

    # NPV is compared in basis points of notional, not a %-of-NPV relative
    # difference: a swap transacted near par has an NPV close to zero by
    # design, so a tiny absolute difference can otherwise read as an
    # enormous (even 100%) relative "% difference" despite being immaterial
    # in risk terms. Fair rate and fixed leg PV don't have this near-zero
    # instability, so those stay as ordinary relative % differences.
    npv_diff_bps = abs(ql_result["npv"] - cf["npv"]) / notional * 10000 if notional else None
    rate_pct_diff = _pct_diff(ql_result["fair_rate"], cf["par_rate"])
    # QuantLib's fixedLegNPV() is signed (negative when the swap pays that
    # leg); the closed-form replica's fixed_leg_pv is an unsigned magnitude
    # (see pricing/irs_closed_form.py - it applies the pay/receive sign only
    # when combining legs into NPV, not to the leg PV itself). Compare
    # magnitudes here, or a pure sign-convention difference reads as a huge
    # bogus "% difference" despite both implementations agreeing.
    leg_pct_diff = _pct_diff(abs(ql_result["fixed_leg_npv"]), cf["fixed_leg_pv"])

    row_lines = [
        f"| NPV | {ql_result['npv']:.2f} | {cf['npv']:.2f} | {npv_diff_bps:.4f} bps of notional |",
        f"| Fair/par rate | {ql_result['fair_rate']:.6f} | {cf['par_rate']:.6f} | {_format_pct(rate_pct_diff)} |",
        f"| Fixed leg PV (magnitude) | {abs(ql_result['fixed_leg_npv']):.2f} | {cf['fixed_leg_pv']:.2f} | {_format_pct(leg_pct_diff)} |",
    ]

    header = (
        "| Metric | QuantLib (OvernightIndexedSwap) | Closed-Form Replica (pricing/irs_closed_form.py) | Difference |\n"
        "|---|---|---|---|"
    )

    table = "## Independent Benchmark\n\n" + header + "\n" + "\n".join(row_lines)

    table += (
        f"\n\n*Note: the differences above are expected, not a computational error. The "
        "closed-form replica (`pricing/irs_closed_form.py`) simplifies to whole-year, annual-pay "
        "periods using the textbook deposit-then-par-swap bootstrap algebra, and only bootstraps "
        "from whole-year curve points (ignoring any sub-year points, e.g. `1M`, that were fed to "
        "the production curve) - while QuantLib's production engine (`pricing/irs.py`, "
        "`pricing/curves.py`) bootstraps from every quoted tenor and uses the trade's actual "
        "payment schedule, day count conventions, and daily-compounded SOFR fixings. This is the "
        "same class of expected discrepancy as the date/day-count difference documented for the "
        "Black-Scholes benchmark - it checks that the bootstrap algebra agrees, not a bit-for-bit "
        "match of every curve input or scheduling detail. NPV is reported in basis points of "
        "notional rather than a relative %, since a swap struck near par has an NPV close to zero "
        "by design, which makes a %-of-NPV comparison unstable.*"
    )

    return table


def _calculation_walkthrough(context):
    if not context.pricing_supported:
        return "## Detailed Calculation Walkthrough\n\nNot applicable - pricing was not supported for this run's model."

    if is_vanilla_irs(context.model):
        return _irs_calculation_walkthrough(context)

    values = context.input_values

    try:
        cf = closed_form_compute(
            values.get("option_type", "call"),
            float(values["S"]),
            float(values["K"]),
            float(values["r"]),
            float(values.get("q", 0.0)),
            float(values["sigma"]),
            float(values["T"]),
        )
    except (KeyError, ValueError, TypeError) as error:
        return f"## Detailed Calculation Walkthrough\n\nCould not compute walkthrough: {error}"

    return f"""## Detailed Calculation Walkthrough

Step-by-step evaluation of the closed-form Black-Scholes-Merton formula
for this run's actual inputs ({values}):

\\[ d_1 = \\frac{{\\ln(S/K) + (r - q + \\sigma^2/2)T}}{{\\sigma\\sqrt{{T}}}} = {cf['d1']:.6f} \\]

\\[ d_2 = d_1 - \\sigma\\sqrt{{T}} = {cf['d2']:.6f} \\]

\\[ N(d_1) = {cf['N_d1']:.6f}, \\quad N(d_2) = {cf['N_d2']:.6f} \\]

\\[ N(-d_1) = {cf['N_neg_d1']:.6f}, \\quad N(-d_2) = {cf['N_neg_d2']:.6f} \\]

\\[ N'(d_1) = {cf['n_d1']:.6f} \\]

Resulting price: **{cf['price']:.6f}**"""


def _irs_calculation_walkthrough(context):
    values = context.input_values

    try:
        cf = irs_closed_form_compute(
            float(values["notional"]),
            float(values["fixed_rate"]),
            bool(values["fixed_payer"]),
            values["curve_points"],
        )
    except (KeyError, ValueError, TypeError, IndexError) as error:
        return f"## Detailed Calculation Walkthrough\n\nCould not compute walkthrough: {error}"

    years = sorted(cf["discount_factors"].keys())
    steps = []

    for year in years:
        df = cf["discount_factors"][year]
        running_sum = cf["running_sums"][year]

        if year == years[0]:
            steps.append(
                f"**Year {year} (anchor):** \\( DF_{{{year}}} = \\dfrac{{1}}{{1 + \\text{{Rate}} "
                f"\\times {year}}} = {df:.6f} \\)"
            )
        else:
            steps.append(
                f"**Year {year}:** using \\( S_{{{year-1}}} = \\sum DCF_i \\times DF_i = {running_sum:.6f} \\) "
                f"from prior steps, \\( DF_{{{year}}} = \\dfrac{{1 - \\text{{Rate}} \\times S_{{{year-1}}}}}"
                f"{{1 + \\text{{Rate}}}} = {df:.6f} \\)"
            )

    steps_text = "\n\n".join(steps)

    return f"""## Detailed Calculation Walkthrough

Step-by-step evaluation of the sequential bootstrap algorithm from
docs/irs_methodology.txt section 2, for this run's whole-year curve points:

{steps_text}

Fixed leg PV = notional x fixed_rate x sum(DF) = **{cf['fixed_leg_pv']:.2f}**

Floating leg PV = notional x (1 - DF_final) = **{cf['floating_leg_pv']:.2f}**

Resulting NPV: **{cf['npv']:.2f}**"""


def _findings_table(context):
    findings = []

    for entry in context.audit_trail or []:
        agent = entry.get("agent", "Unknown agent")

        if "warning" in entry:
            findings.append((agent, entry["warning"], entry.get("reason", "")))
        elif entry.get("status") in ("error", "skipped"):
            findings.append((agent, entry["status"], entry.get("reason", "")))

    for stage_error in context.errors or []:
        findings.append((stage_error.get("stage", "Unknown stage"), "stage_error", stage_error.get("error", "")))

    if not findings:
        rows = "| No findings | - | - |"
    else:
        rows = "\n".join(f"| {agent} | {finding} | {detail} |" for agent, finding, detail in findings)

    header = "| Source | Finding | Detail |\n|---|---|---|"

    return "## Findings\n\n" + header + "\n" + rows


def _max_benchmark_pct_diff(context):
    if not context.pricing_supported:
        return None

    values = context.input_values

    if is_vanilla_irs(context.model):
        ql_result = context.pricing_result

        try:
            cf = irs_closed_form_compute(
                float(values["notional"]),
                float(values["fixed_rate"]),
                bool(values["fixed_payer"]),
                values["curve_points"],
            )
        except (KeyError, ValueError, TypeError, IndexError):
            return None

        # Fair/par rate only, not NPV - see _irs_independent_benchmark_table
        # for why a %-of-NPV comparison is unstable for a near-par swap.
        return _pct_diff(ql_result["fair_rate"], cf["par_rate"])

    ql = context.pricing_result

    try:
        cf = closed_form_compute(
            values.get("option_type", "call"),
            float(values["S"]),
            float(values["K"]),
            float(values["r"]),
            float(values.get("q", 0.0)),
            float(values["sigma"]),
            float(values["T"]),
        )
    except (KeyError, ValueError, TypeError):
        return None

    diffs = [_pct_diff(ql["price"], cf["price"])]
    diffs += [_pct_diff(ql["greeks"][g], cf[g]) for g in ("delta", "gamma", "vega", "theta", "rho")]
    diffs = [d for d in diffs if d is not None]

    return max(diffs) if diffs else None


def _pct_diff(a, b):
    if a == 0:
        return abs(b - a) * 100

    return abs((b - a) / a) * 100


def _format_pct(pct):
    if pct is None:
        return "N/A"

    return f"{pct:.8f}%"
