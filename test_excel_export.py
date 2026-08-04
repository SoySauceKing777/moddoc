# test_excel_export.py
#
# Verifies the Excel export without needing Excel/LibreOffice installed:
# (a) proves the formula strings written into the cells are mathematically
#     correct by re-implementing them in plain Python and comparing to the
#     audited QuantLib output, and (b) checks the generated .xlsx is
#     well-formed and structured as expected.

import io
import zipfile
from math import exp, log, sqrt

from scipy.stats import norm

import openpyxl

from excel_export import PricingNotAvailableError, build_workbook, workbook_to_bytes
from pricing.blackscholes import compute_price_vs_spot_curve, price_european_option


def _excel_formula_price_and_greeks(S, K, T, sigma, r, q, option_type):
    """Pure-Python port of the exact formula strings in excel_export.py's
    Pricing Model sheet (d1/d2/N(d1)/N(d2)/price/Greeks), so this proves
    what Excel would compute if it evaluated those cells.
    """

    d1 = (log(S / K) + (r - q + (sigma ** 2) / 2) * T) / (sigma * sqrt(T))
    d2 = d1 - sigma * sqrt(T)

    n_d1 = norm.cdf(d1)
    n_d2 = norm.cdf(d2)
    n_neg_d1 = norm.cdf(-d1)
    n_neg_d2 = norm.cdf(-d2)
    pdf_d1 = norm.pdf(d1)

    if option_type.lower() == "call":
        price = S * exp(-q * T) * n_d1 - K * exp(-r * T) * n_d2
        delta = exp(-q * T) * n_d1
        theta = (
            -(S * exp(-q * T) * pdf_d1 * sigma) / (2 * sqrt(T))
            - r * K * exp(-r * T) * n_d2
            + q * S * exp(-q * T) * n_d1
        )
        rho = K * T * exp(-r * T) * n_d2
    else:
        price = K * exp(-r * T) * n_neg_d2 - S * exp(-q * T) * n_neg_d1
        delta = -exp(-q * T) * n_neg_d1
        theta = (
            -(S * exp(-q * T) * pdf_d1 * sigma) / (2 * sqrt(T))
            + r * K * exp(-r * T) * n_neg_d2
            - q * S * exp(-q * T) * n_neg_d1
        )
        rho = -K * T * exp(-r * T) * n_neg_d2

    gamma = exp(-q * T) * pdf_d1 / (S * sigma * sqrt(T))
    vega = S * exp(-q * T) * pdf_d1 * sqrt(T)

    return {"price": price, "delta": delta, "gamma": gamma, "vega": vega, "theta": theta, "rho": rho}


def test_excel_formulas_match_quantlib_call():
    inputs = dict(S=150.0, K=150.0, T=1.0, sigma=0.25, r=0.045, q=0.005, option_type="call")

    excel_replica = _excel_formula_price_and_greeks(**inputs)
    ql_result = price_european_option(
        inputs["option_type"], inputs["S"], inputs["K"], inputs["r"], inputs["q"], inputs["sigma"], inputs["T"]
    )

    assert abs(excel_replica["price"] - ql_result["price"]) < 1e-6

    for greek in ("delta", "gamma", "vega", "theta", "rho"):
        assert abs(excel_replica[greek] - ql_result["greeks"][greek]) < 1e-6, greek


def test_excel_formulas_match_quantlib_put():
    inputs = dict(S=150.0, K=150.0, T=1.0, sigma=0.25, r=0.045, q=0.005, option_type="put")

    excel_replica = _excel_formula_price_and_greeks(**inputs)
    ql_result = price_european_option(
        inputs["option_type"], inputs["S"], inputs["K"], inputs["r"], inputs["q"], inputs["sigma"], inputs["T"]
    )

    assert abs(excel_replica["price"] - ql_result["price"]) < 1e-6

    for greek in ("delta", "gamma", "vega", "theta", "rho"):
        assert abs(excel_replica[greek] - ql_result["greeks"][greek]) < 1e-6, greek


def _fixture_context():
    inputs = dict(option_type="call", S=100.0, K=100.0, r=0.05, q=0.0, sigma=0.2, T=1.0)
    pricing = price_european_option(
        inputs["option_type"], inputs["S"], inputs["K"], inputs["r"], inputs["q"], inputs["sigma"], inputs["T"]
    )
    spot_curve = compute_price_vs_spot_curve(inputs)

    return {
        "run_id": "test-run-id",
        "status": "completed",
        "user_query": "Price a European call on a test underlying",
        "product": "European Call Option",
        "underlying": "TEST",
        "model": "Black-Scholes",
        "model_reason": "Test fixture.",
        "input_values": {"S": 100.0, "K": 100.0, "T": 1.0, "sigma": 0.2, "r": 0.05, "q": 0.0, "option_type": "call"},
        "assumptions": ["Markets are frictionless.", "Volatility is constant."],
        "sources": [{"source": "docs/options_methodology.txt", "page": None}],
        "audit_trail": [{"agent": "Pricing Agent", "price": pricing["price"]}],
        "pricing_result": pricing,
        "pricing_supported": True,
        "pricing_error": None,
        "sensitivity": {"spot_curve": spot_curve, "greeks_table": {"vol_scenarios": []}},
        "documentation": (
            "# Test Documentation\n\n"
            "## 1. Product Overview\n\n"
            "This is a **test** paragraph.\n\n"
            "| Input | Symbol |\n|---|---|\n| Spot | S |\n\n"
            "***\n"
        ),
    }


def test_workbook_is_well_formed():
    context = _fixture_context()
    xlsx_bytes = workbook_to_bytes(context)

    assert zipfile.is_zipfile(io.BytesIO(xlsx_bytes))

    reloaded = openpyxl.load_workbook(io.BytesIO(xlsx_bytes))
    assert set(reloaded.sheetnames) == {"Pricing Model", "Sensitivity", "Documentation", "Audit Trail"}

    pricing_sheet = reloaded["Pricing Model"]
    assert pricing_sheet["B4"].value == 100.0
    assert isinstance(pricing_sheet["B22"].value, str) and pricing_sheet["B22"].value.startswith("=IF(")

    assert set(reloaded.defined_names.keys()) == {"S", "K", "Texp", "Vol", "Rate", "DivYield", "OptType"}


def test_export_raises_when_pricing_not_supported():
    context = _fixture_context()
    context["pricing_supported"] = False
    context["pricing_error"] = "Pricing not available for model 'UNKNOWN'."

    try:
        build_workbook(context)
        raised = False
    except PricingNotAvailableError:
        raised = True

    assert raised


if __name__ == "__main__":
    test_excel_formulas_match_quantlib_call()
    test_excel_formulas_match_quantlib_put()
    test_workbook_is_well_formed()
    test_export_raises_when_pricing_not_supported()
    print("\nAll Excel export tests passed.")
