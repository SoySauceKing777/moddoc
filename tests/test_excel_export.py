# test_excel_export.py
#
# Verifies the Excel export without needing Excel/LibreOffice installed:
# (a) proves the formula strings written into the cells are mathematically
#     correct by re-implementing them in plain Python and comparing to the
#     audited QuantLib output, and (b) checks the generated .xlsx is
#     well-formed and structured as expected.

import io
import zipfile

import openpyxl

from excel_export import PricingNotAvailableError, build_workbook, workbook_to_bytes
from pricing.blackscholes import compute_price_vs_spot_curve, price_european_option
from pricing.closed_form import compute as closed_form_compute


def test_excel_formulas_match_quantlib_call():
    inputs = dict(S=150.0, K=150.0, T=1.0, sigma=0.25, r=0.045, q=0.005, option_type="call")

    excel_replica = closed_form_compute(
        inputs["option_type"], inputs["S"], inputs["K"], inputs["r"], inputs["q"], inputs["sigma"], inputs["T"]
    )
    ql_result = price_european_option(
        inputs["option_type"], inputs["S"], inputs["K"], inputs["r"], inputs["q"], inputs["sigma"], inputs["T"]
    )

    assert abs(excel_replica["price"] - ql_result["price"]) < 1e-6

    for greek in ("delta", "gamma", "vega", "theta", "rho"):
        assert abs(excel_replica[greek] - ql_result["greeks"][greek]) < 1e-6, greek


def test_excel_formulas_match_quantlib_put():
    inputs = dict(S=150.0, K=150.0, T=1.0, sigma=0.25, r=0.045, q=0.005, option_type="put")

    excel_replica = closed_form_compute(
        inputs["option_type"], inputs["S"], inputs["K"], inputs["r"], inputs["q"], inputs["sigma"], inputs["T"]
    )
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

    # Cross-check %Diff cells (rows 30-35) must be live formulas, not
    # pasted numbers, so they stay correct if a reviewer edits an input.
    for row in range(30, 36):
        diff_cell = pricing_sheet.cell(row=row, column=3).value
        assert isinstance(diff_cell, str) and diff_cell.startswith("="), f"row {row}: {diff_cell!r}"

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
