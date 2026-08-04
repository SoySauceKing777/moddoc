# test_blackscholes.py
#
# Standalone smoke test for the deterministic pricing module, independent
# of the LLM/agent pipeline. Checks the QuantLib wrapper against a known
# textbook Black-Scholes value.

from pricing.blackscholes import price_european_option, compute_price_vs_spot_curve, compute_greeks_table


def test_atm_european_call_matches_textbook_value():
    result = price_european_option(
        option_type="call",
        spot=100,
        strike=100,
        risk_free_rate=0.05,
        dividend_yield=0.0,
        volatility=0.2,
        maturity_years=1.0,
    )

    print("ATM European call:", result)

    assert 10.3 < result["price"] < 10.6, f"price {result['price']} outside expected range"
    assert 0.6 < result["greeks"]["delta"] < 0.65, f"delta {result['greeks']['delta']} outside expected range"


def test_price_vs_spot_curve_is_monotonic_for_call():
    curve = compute_price_vs_spot_curve(
        {"S": 100, "K": 100, "r": 0.05, "q": 0.0, "sigma": 0.2, "T": 1.0, "option_type": "call"}
    )

    print("Spot curve sample:", curve["spots"][:3], curve["prices"][:3])

    assert len(curve["spots"]) == len(curve["prices"]) == 21
    assert all(a <= b for a, b in zip(curve["prices"], curve["prices"][1:])), "call price should rise with spot"


def test_greeks_table_vol_scenarios():
    table = compute_greeks_table(
        {"S": 100, "K": 100, "r": 0.05, "q": 0.0, "sigma": 0.2, "T": 1.0, "option_type": "call"}
    )

    print("Greeks table:", table)

    assert len(table["vol_scenarios"]) == 3
    prices = [row["price"] for row in table["vol_scenarios"]]
    assert prices[0] < prices[1] < prices[2], "higher volatility should increase call price"


if __name__ == "__main__":
    test_atm_european_call_matches_textbook_value()
    test_price_vs_spot_curve_is_monotonic_for_call()
    test_greeks_table_vol_scenarios()
    print("\nAll Black-Scholes pricing tests passed.")
