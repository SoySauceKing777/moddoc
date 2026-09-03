# agents/documentation_agent.py

from datetime import datetime

from pricing.closed_form import compute as closed_form_compute
from pricing.engine import discover_engines
from pricing.irs import is_vanilla_irs
from pricing.irs_closed_form import compute as irs_closed_form_compute

from .base_agent import BaseAgent

_GATING_STATUSES = ("pass", "fail", "error")


def _model_name(context):
    return context.model or "Unknown model"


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
        # Largest prompt in the pipeline (retrieved context, pricing/
        # sensitivity results, sources all folded in) and quality-critical -
        # stays on the default model/effort, with a bigger budget ceiling
        # than the smaller agents. No invoke() override needed: the base
        # class now defaults to Claude too (it used to default to Ollama,
        # which was timing out on this stage's large prompt - that's why
        # this override existed).
        super().__init__("Documentation Agent", max_budget_usd=0.75)

    def run(self, context):

        sources_text = "\n".join(
            [_format_source(source) for source in context.sources]
        )

        print("\nRETRIEVED CONTEXT:")
        print(context.retrieved_context)
        print("\nEND CONTEXT\n")

        pricing_text = format_pricing(context)
        sensitivity_text = format_sensitivity(context)

        assumptions_instruction = (
            "4. Assumptions - present the ASSUMPTIONS listed above, organized into whatever "
            "categories genuinely fit them. Do not invent or add assumptions beyond what is listed."
        )
        limitations_instruction = (
            "6. Limitations and Weaknesses - ground this section in the SENSITIVITY ANALYSIS "
            "above and the ORE CONTEXT/ASSUMPTIONS above. Discuss only limitations that follow "
            "from the stated assumptions or the retrieved reference material - do not assert a "
            "limitation the provided context does not support."
        )

        adaptation_block = ""
        model_selection_instruction = "2. Model Selection Rationale"
        if context.engine_adaptation_note:
            adaptation_block = f"""
ENGINE ADAPTATION
This model is an ADAPTATION of an already-wired engine to this product, not a
purpose-built one: {context.engine_adaptation_note}
"""
            model_selection_instruction = (
                "2. Model Selection Rationale - state plainly that this is an adaptation of an "
                "existing engine (per ENGINE ADAPTATION above), explain the equivalence being "
                "relied on, and why it is exact rather than an approximation. Do not present it "
                "as if it were a purpose-built engine for this product."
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
{adaptation_block}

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
{model_selection_instruction}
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

        context.audit_trail.append({"agent": self.name, "usage": self.last_usage})

        front_matter = "\n\n".join(
            [
                _governance_block(context),
                _sign_off_table(context),
                _risk_scorecard(context),
                _notation_table(context),
                _calibration_methodology_block(context),
                _input_review_table(context),
            ]
        )

        appendix = "\n\n".join(
            [
                _validation_checks_table(context),
                _convention_sensitivity_table(context),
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

    if source.get("type") == "web":
        return f"{source['source']} (ORE web search)"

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

    gating_checks = [check for check in (context.validation_results or []) if check.status in _GATING_STATUSES]

    if gating_checks:
        passed = sum(1 for check in gating_checks if check.status == "pass")
        benchmark_text = (
            f"**Structured validation checks:** {passed} of {len(gating_checks)} automated, "
            "falsifiable checks passed this run (put-call parity, limiting cases, cross-engine "
            "reconciliation, curve-bootstrap consistency, economics-derived invariants, and "
            "independent-benchmark cross-checks where applicable) - see the Model Invariants, "
            "Limiting-Case & Cross-Engine Checks and Independent Benchmark sections below for "
            "the full detail and any explained discrepancy."
        )
    else:
        benchmark_text = (
            "**Structured validation checks:** No automated validation checks were computed for "
            "this run."
        )

    return f"""## Model Governance & Validation Status

**Model:** {_model_name(context)}
**Pricing engine:** {engine}
**Documentation generated:** {datetime.now().isoformat()}
**Run ID:** {context.run_id or "N/A (CLI run)"}

{benchmark_text}

**Validation status:** This is a feasibility demonstration build. The checks above are
automated and falsifiable, but they are not a substitute for formal model risk
validation (e.g. SR 11-7 or an equivalent framework), independent model risk
management review, or backtesting against observed market prices. Do not use
for production pricing decisions without such review."""


def _sign_off_table(context):
    gating_checks = [check for check in (context.validation_results or []) if check.status in _GATING_STATUSES]

    if gating_checks:
        passed = sum(1 for check in gating_checks if check.status == "pass")
        validation_person_team = f"Automated cross-check only - {passed}/{len(gating_checks)} structured checks passed (see Model Risk Scorecard)"
        validation_status = "Automated only" if passed == len(gating_checks) else "Automated only - review required"
    else:
        validation_person_team = "No automated validation checks were computed for this run"
        validation_status = "Automated only"

    return f"""## Governance & Sign-off

| Governance Process | Date | Person/Team | Status |
|---|---|---|---|
| Prepared by | {datetime.now().date().isoformat()} | ModDoc automated documentation pipeline | Complete |
| Independent Validation | {datetime.now().date().isoformat()} | {validation_person_team} | {validation_status} |
| Peer Review | - | - | Pending - requires human reviewer |
| Model Owner Review | - | - | Pending - requires human reviewer |"""


def _checks_basis_line(checks, empty_text):
    if not checks:
        return empty_text

    gating = [check for check in checks if check.status in _GATING_STATUSES]
    info = [check for check in checks if check.status == "info"]

    if not gating:
        return f"{len(info)} informational checks recorded (materiality context only, not a pass/fail signal) - see appendix."

    passed = sum(1 for check in gating if check.status == "pass")
    line = f"{passed}/{len(gating)} checks passed this run"

    failed_or_errored = [check for check in gating if check.status != "pass"]
    if failed_or_errored:
        line += " - **" + ", ".join(f"{check.name} ({check.status})" for check in failed_or_errored) + "**"

    if info:
        line += f"; plus {len(info)} informational checks (see appendix)."

    return line


def _risk_scorecard(context):
    if not context.pricing_supported:
        return "## Model Risk Scorecard\n\nNot applicable - pricing was not supported for this run's model."

    engine = discover_engines().get(context.model)
    results = context.validation_results or []
    autofetched_count = len(context.autofetched_inputs or {})
    total_inputs = len(context.inputs or [])

    model_basis = engine.description if engine else "N/A"
    data_basis = (
        f"{autofetched_count} of {total_inputs} inputs were autofetched from live market data "
        f"this run; the remainder were user-supplied - see Input Data Review and Parameter "
        f"Calibration Methodology below."
    )
    invariants_basis = _checks_basis_line(
        [check for check in results if check.category in ("invariant", "limiting_case", "cross_engine")],
        "No invariant/limiting-case/cross-engine checks defined for this model.",
    )
    benchmark_basis = _checks_basis_line(
        [check for check in results if check.category == "independent_benchmark"],
        "No independent-benchmark checks defined for this model.",
    )

    return f"""## Model Risk Scorecard

| Dimension | Basis (this run) |
|---|---|
| Model | {model_basis} |
| Data & Calibration | {data_basis} |
| Model Invariants, Limiting-Case & Cross-Engine Checks | {invariants_basis} |
| Independent Benchmarking | {benchmark_basis} |
| Monitoring & Backtesting | No backtesting against observed market prices or ongoing performance monitoring exists in this build. |

See Model Governance & Validation Status above for this build's overall validation posture."""


def _notation_table(context):
    if not context.inputs:
        return "## Notation\n\nNo inputs recorded for this run."

    rows = "\n".join(
        f"| {item.get('symbol', '')} | {item.get('name', '')} | {item.get('description', '')} |"
        for item in context.inputs
    )

    return "## Notation\n\n| Symbol | Name | Description |\n|---|---|---|\n" + rows


def _calibration_methodology_block(context):
    autofetched = context.autofetched_inputs or {}

    lines = []
    for item in context.inputs or []:
        symbol = item.get("symbol", "")
        name = item.get("name", symbol)
        fetched = autofetched.get(symbol)

        if fetched:
            lines.append(
                f"- **{name} ({symbol})**: autofetched live via {fetched['source']} "
                f"(ticker {fetched['ticker']}) this run."
            )
        else:
            description = item.get("description", "")
            suffix = f" {description}" if description else ""
            lines.append(f"- **{name} ({symbol})**: user-supplied this run.{suffix}")

    market_data_notes = [
        entry.get("reason", entry.get("warning"))
        for entry in context.audit_trail or []
        if entry.get("agent") == "Market Data Agent" and "warning" in entry
    ]

    notes_block = (
        "\n\n" + "\n".join(f"- {note}" for note in market_data_notes) if market_data_notes else ""
    )

    body = "\n".join(lines) if lines else "No inputs recorded for this run."

    return (
        "## Parameter Calibration Methodology (Reference)\n\n"
        "How each input for this run was actually sourced, per the Market Data Agent's "
        "autofetch attempt and the human input checkpoint (see Input Data Review below for "
        "the values actually submitted):\n\n"
        + body
        + notes_block
    )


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


def _render_checks_table(title, checks, columns_note=""):
    if not checks:
        return f"## {title}\n\nNot applicable - no such checks are defined for this run's model."

    rows = "\n".join(
        f"| {check.name} | {check.category} | {check.status} | {check.detail} |" for check in checks
    )
    header = "| Check | Category | Status | Detail |\n|---|---|---|---|"

    table = f"## {title}\n\n{columns_note}" + header + "\n" + rows

    explanations = [check.explanation for check in checks if check.explanation]
    if explanations:
        table += "\n\n" + "\n\n".join(f"*{explanation}*" for explanation in explanations)

    return table


def _validation_checks_table(context):
    if not context.pricing_supported:
        return "## Model Invariants, Limiting-Case & Cross-Engine Checks\n\nNot applicable - pricing was not supported for this run's model."

    checks = [
        check
        for check in (context.validation_results or [])
        if check.category in ("invariant", "limiting_case", "cross_engine")
    ]

    return _render_checks_table("Model Invariants, Limiting-Case & Cross-Engine Checks", checks)


def _convention_sensitivity_table(context):
    if not context.pricing_supported:
        return "## Convention Sensitivity\n\nNot applicable - pricing was not supported for this run's model."

    checks = [check for check in (context.validation_results or []) if check.category == "convention_sensitivity"]

    if not checks:
        return "## Convention Sensitivity\n\nNot applicable - no convention-sensitivity checks are defined for this run's model."

    rows = "\n".join(f"| {check.name} | {check.detail} |" for check in checks)
    header = "| Check | Detail |\n|---|---|"

    return "## Convention Sensitivity\n\n" + header + "\n" + rows


def _independent_benchmark_table(context):
    if not context.pricing_supported:
        return "## Independent Benchmark\n\nNot applicable - pricing was not supported for this run's model."

    checks = [check for check in (context.validation_results or []) if check.category == "independent_benchmark"]

    columns_note = (
        "For this model, these checks are informational (`info`) rather than pass/fail - see the "
        "explanation below each table for why.\n\n"
        if checks and all(check.status == "info" for check in checks)
        else ""
    )

    return _render_checks_table("Independent Benchmark", checks, columns_note)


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
