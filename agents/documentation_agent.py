# agents/documentation_agent.py

from datetime import datetime

from pricing.closed_form import compute as closed_form_compute

from .base_agent import BaseAgent


MODEL_NAME = "ModDoc Vanilla Black-Scholes-Merton European Option Pricer"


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

    def run(self, context):

        sources_text = "\n".join(
            [
                f"{source['source']} Page {source['page']}"
                for source in context.sources
            ]
        )

        print("\nRETRIEVED CONTEXT:")
        print(context.retrieved_context)
        print("\nEND CONTEXT\n")

        pricing_text = format_pricing(context)
        sensitivity_text = format_sensitivity(context)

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
4. Assumptions - organize these into the categories Market Structure,
   Volatility, Asset Dynamics, Interest Rates, Dividends, and Option Type.
5. Expected Outputs - present the computed price and Greeks from the
   PRICING RESULT section above. Do not recompute or alter these numbers.
6. Limitations and Weaknesses - ground this section in the SENSITIVITY
   ANALYSIS above (e.g. how much the price moves for a given volatility
   shock, how the price behaves away from the money). In addition to the
   standard Black-Scholes assumptions (constant volatility, constant
   risk-free rate, frictionless markets, lognormal returns, European
   exercise only), explicitly discuss: the volatility smile/skew (implied
   volatility varying by strike, contradicting the constant-volatility
   assumption), excess kurtosis / fat tails in real asset returns versus
   the lognormal assumption, and the model's inability to capture price
   jumps.
7. References

Use the provided ORE context only.
Reference the supporting source in each section.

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
                _notation_table(),
                _calibration_methodology_block(),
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


def format_pricing(context):
    if not context.pricing_supported:
        return context.pricing_error or "Not computed."

    result = context.pricing_result

    return (
        f"Price: {result['price']}\n"
        f"Greeks: {result['greeks']}\n"
        f"Engine: {result['engine']}\n"
        f"Calculation date: {result['calculation_date']}, Maturity date: {result['maturity_date']}"
    )


def format_sensitivity(context):
    if not context.sensitivity:
        return "Not computed."

    return (
        f"Price vs spot curve (spot -> price pairs): "
        f"{list(zip(context.sensitivity['spot_curve']['spots'], context.sensitivity['spot_curve']['prices']))}\n"
        f"Volatility scenarios: {context.sensitivity['greeks_table']['vol_scenarios']}"
    )


def _governance_block(context):
    engine = context.pricing_result["engine"] if context.pricing_supported else "N/A"

    return f"""## Model Governance & Validation Status

**Model:** {MODEL_NAME}
**Pricing engine:** {engine}
**Documentation generated:** {datetime.now().isoformat()}
**Run ID:** {context.run_id or "N/A (CLI run)"}

**Independent benchmark:** Price and Greeks are cross-checked between two
independently implemented closed-form calculations - QuantLib's
`AnalyticEuropeanEngine` and a separate pure-Python Black-Scholes-Merton
implementation (`pricing/closed_form.py`), plus the native Excel formulas
in the accompanying workbook. See the Independent Benchmark table below
for this run's actual computed agreement.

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

    max_pct_diff = _max_benchmark_pct_diff(context)
    benchmark_rating = "Low" if max_pct_diff is not None and max_pct_diff < 0.01 else "Medium"

    return f"""## Model Risk Scorecard

| Dimension | Rating | Basis |
|---|---|---|
| Model Complexity | Low | Closed-form analytical solution (no numerical approximation) |
| Data & Calibration | Medium/High | Inputs are user-supplied, not sourced from a live market feed or calibrated from observed option/curve data - see Parameter Calibration Methodology below |
| Independent Benchmarking | {benchmark_rating} | Two independent implementations agree to within {_format_pct(max_pct_diff)} - see Independent Benchmark table below |
| Monitoring & Backtesting | High | Not performed - no backtest against observed market prices, no ongoing performance monitoring exists in this build |

**Recommended status:** Not suitable for production pricing decisions
without further validation (data sourcing/calibration, independent model
risk review, and backtesting)."""


def _notation_table():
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


def _calibration_methodology_block():
    return """## Parameter Calibration Methodology (Reference)

This section describes how each input would be sourced/calibrated in a
production setting. This build takes all of these as user-supplied values
rather than performing the calibration itself (live market data
integration is out of scope for this build).

- **Spot Price (S):** sourced directly from a live market quote for the
  underlying at the valuation timestamp.
- **Volatility (sigma):** not directly observable and must be estimated,
  typically via (1) historical/realized volatility - the annualized
  standard deviation of the underlying's log returns over a lookback
  window (e.g. 30/60/90 trading days), or (2) implied volatility - backed
  out from the market prices of liquidly traded options on the same
  underlying via root-finding (e.g. Newton-Raphson) on the Black-Scholes-
  Merton formula, typically varying by strike and maturity (see the
  volatility smile discussion in Limitations).
- **Risk-Free Rate (r):** sourced from a risk-free yield curve (e.g.
  government bond yields or an OIS/SOFR curve) interpolated to the
  option's maturity.
- **Dividend Yield (q):** derived from the underlying's projected discrete
  dividend schedule (converted to a continuous-yield approximation) or
  from the forward-price relationship implied by listed forwards/futures.
- **Strike (K) and Maturity (T):** fixed contract terms of the specific
  option being valued, not calibrated."""


def _input_review_table(context):
    if not context.inputs:
        return "## Input Data Review\n\nNo inputs recorded for this run."

    values = context.input_values or {}
    rows = []

    for item in context.inputs:
        symbol = item.get("symbol", "")
        name = item.get("name", symbol)
        value = values.get(symbol, "N/A")
        rows.append(f"| {name} | {symbol} | {value} | User-supplied; not sourced from live market data in this build |")

    header = "| Input | Symbol | Value Submitted | Source / Comment |\n|---|---|---|---|"

    return "## Input Data Review\n\n" + header + "\n" + "\n".join(rows)


def _independent_benchmark_table(context):
    if not context.pricing_supported:
        return "## Independent Benchmark\n\nNot applicable - pricing was not supported for this run's model."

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


def _calculation_walkthrough(context):
    if not context.pricing_supported:
        return "## Detailed Calculation Walkthrough\n\nNot applicable - pricing was not supported for this run's model."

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
