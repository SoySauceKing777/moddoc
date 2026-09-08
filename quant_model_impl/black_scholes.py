"""
quant_model_impl/black_scholes.py - the actual numerical pricer for the
Black-Scholes-Merton model. This is the ONE place in this repository
where an option price is computed. quant_model_ontology.ttl's
qf:BlackScholesMerton_Implementation individual points here
(qf:pythonPath "quant_model_impl.black_scholes.black_scholes_price"); the
OWL-RL reasoning in quant_model_graph.py never touches this file and
never computes a price itself - see that module's docstring.

Formulas implemented (matching qf:BlackScholesMerton_CallFormula /
qf:BlackScholesMerton_PutFormula in quant_model_ontology.ttl, citing
Black & Scholes 1973 and Merton 1973's continuous-dividend-yield
extension - see quant_model_sources/black_scholes_merton.json):

    d1 = (ln(S/K) + (r - q + sigma^2/2) T) / (sigma sqrt(T))
    d2 = d1 - sigma sqrt(T)
    call = S e^(-qT) N(d1) - K e^(-rT) N(d2)
    put  = K e^(-rT) N(-d2) - S e^(-qT) N(-d1)

Only the Python standard library is used (math.erf for the standard
normal CDF) - no new dependency was justified for one formula.
"""

from __future__ import annotations

import math


def _norm_cdf(x: float) -> float:
    """Standard normal CDF via math.erf - exact (to floating-point
    precision), not an approximation formula, and needs no dependency
    beyond the standard library."""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def black_scholes_price(
    spot: float,
    strike: float,
    risk_free_rate: float,
    volatility: float,
    time_to_maturity: float,
    dividend_yield: float = 0.0,
    option_type: str = "call",
) -> float:
    """Closed-form Black-Scholes-Merton price for a European call or put.

    Raises ValueError for non-positive spot/strike/volatility/maturity
    (the formula is undefined there) rather than silently returning a
    nonsense number.
    """
    if spot <= 0 or strike <= 0:
        raise ValueError("spot and strike must be positive")
    if volatility <= 0:
        raise ValueError("volatility must be positive")
    if time_to_maturity <= 0:
        raise ValueError("time_to_maturity must be positive")
    if option_type not in ("call", "put"):
        raise ValueError("option_type must be 'call' or 'put'")

    sqrt_t = math.sqrt(time_to_maturity)
    d1 = (
        math.log(spot / strike)
        + (risk_free_rate - dividend_yield + 0.5 * volatility**2) * time_to_maturity
    ) / (volatility * sqrt_t)
    d2 = d1 - volatility * sqrt_t

    discounted_spot = spot * math.exp(-dividend_yield * time_to_maturity)
    discounted_strike = strike * math.exp(-risk_free_rate * time_to_maturity)

    if option_type == "call":
        return discounted_spot * _norm_cdf(d1) - discounted_strike * _norm_cdf(d2)
    return discounted_strike * _norm_cdf(-d2) - discounted_spot * _norm_cdf(-d1)


if __name__ == "__main__":
    # Re-runnable proof this file's numbers are internally consistent -
    # not a memorized "golden value" that could itself encode a
    # transcription error, but mathematical properties any correct
    # implementation of the formula must satisfy. See
    # tests/test_quant_models.py for the same checks under pytest.
    print("=== black_scholes.py self-check ===\n")

    S, K, r, sigma, T, q = 100.0, 100.0, 0.05, 0.20, 1.0, 0.01
    call = black_scholes_price(S, K, r, sigma, T, q, "call")
    put = black_scholes_price(S, K, r, sigma, T, q, "put")

    parity_lhs = call - put
    parity_rhs = S * math.exp(-q * T) - K * math.exp(-r * T)
    parity_ok = abs(parity_lhs - parity_rhs) < 1e-9
    print(f"[{'PASS' if parity_ok else 'FAIL'}] put-call parity: C - P == S e^-qT - K e^-rT ({parity_lhs:.6f} vs {parity_rhs:.6f})")

    call_up = black_scholes_price(S * 1.01, K, r, sigma, T, q, "call")
    monotonic_ok = call_up > call
    print(f"[{'PASS' if monotonic_ok else 'FAIL'}] call price increases in spot")

    call_low_vol = black_scholes_price(S, K, r, 1e-4, T, q, "call")
    forward_intrinsic = max(S * math.exp(-q * T) - K * math.exp(-r * T), 0.0)
    limit_ok = abs(call_low_vol - forward_intrinsic) < 1e-3
    print(f"[{'PASS' if limit_ok else 'FAIL'}] as sigma -> 0, call price -> discounted forward intrinsic value ({call_low_vol:.6f} vs {forward_intrinsic:.6f})")

    print(f"\nExample: S={S} K={K} r={r} sigma={sigma} T={T} q={q} -> call={call:.4f}, put={put:.4f}")
