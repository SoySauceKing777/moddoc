# pricing/closed_form.py
#
# Pure-Python Black-Scholes-Merton closed-form implementation - no QuantLib.
# Exists specifically to serve as an INDEPENDENT second implementation of
# the same math in pricing/blackscholes.py (which wraps QuantLib), so the
# two can be cross-checked against each other. Also exposes the
# intermediate values (d1, d2, N(d1), ...) that QuantLib's engine doesn't
# surface, for a step-by-step calculation walkthrough in documentation.

from math import exp, log, sqrt

from scipy.stats import norm


def compute(option_type, S, K, r, q, sigma, T) -> dict:
    """Price a vanilla European option and return the full calculation,
    including intermediate values, using the closed-form Black-Scholes-
    Merton formula (Hull's convention, continuous dividend yield q).
    """

    d1 = (log(S / K) + (r - q + (sigma ** 2) / 2) * T) / (sigma * sqrt(T))
    d2 = d1 - sigma * sqrt(T)

    N_d1 = norm.cdf(d1)
    N_d2 = norm.cdf(d2)
    N_neg_d1 = norm.cdf(-d1)
    N_neg_d2 = norm.cdf(-d2)
    n_d1 = norm.pdf(d1)

    if option_type.lower() == "call":
        price = S * exp(-q * T) * N_d1 - K * exp(-r * T) * N_d2
        delta = exp(-q * T) * N_d1
        theta = (
            -(S * exp(-q * T) * n_d1 * sigma) / (2 * sqrt(T))
            - r * K * exp(-r * T) * N_d2
            + q * S * exp(-q * T) * N_d1
        )
        rho = K * T * exp(-r * T) * N_d2
    else:
        price = K * exp(-r * T) * N_neg_d2 - S * exp(-q * T) * N_neg_d1
        delta = -exp(-q * T) * N_neg_d1
        theta = (
            -(S * exp(-q * T) * n_d1 * sigma) / (2 * sqrt(T))
            + r * K * exp(-r * T) * N_neg_d2
            - q * S * exp(-q * T) * N_neg_d1
        )
        rho = -K * T * exp(-r * T) * N_neg_d2

    gamma = exp(-q * T) * n_d1 / (S * sigma * sqrt(T))
    vega = S * exp(-q * T) * n_d1 * sqrt(T)

    return {
        "d1": d1,
        "d2": d2,
        "N_d1": N_d1,
        "N_d2": N_d2,
        "N_neg_d1": N_neg_d1,
        "N_neg_d2": N_neg_d2,
        "n_d1": n_d1,
        "price": price,
        "delta": delta,
        "gamma": gamma,
        "vega": vega,
        "theta": theta,
        "rho": rho,
    }
