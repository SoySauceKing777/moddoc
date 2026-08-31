# agents/market_data_agent.py

from yfinance.exceptions import YFRateLimitError

from market_data.fetch import (
    fetch_dividend_yield,
    fetch_historical_volatility,
    fetch_risk_free_rate,
    fetch_spot_price,
    resolve_ticker,
)
from pricing.irs import is_vanilla_irs

# Which of the canonical Black-Scholes symbols this agent can attempt to
# autofetch, and how. Strike (K) and time-to-maturity (T) are contract
# terms of the specific option being valued, not market-observable
# quantities, so they are deliberately excluded here and remain
# user-supplied.
FETCHERS = {
    "S": ("fetch_spot_price(ticker)", lambda ticker: fetch_spot_price(ticker)),
    "q": ("fetch_dividend_yield(ticker)", lambda ticker: fetch_dividend_yield(ticker)),
    "sigma": ("fetch_historical_volatility(ticker, 90d)", lambda ticker: fetch_historical_volatility(ticker)),
    "r": ("fetch_risk_free_rate() [^IRX 13-week T-bill]", lambda ticker: fetch_risk_free_rate()),
}


# Deterministic pipeline step (not an LLM agent, matching the precedent set
# by RetrievalAgent/PricingAgent) that autonomously fetches live market
# data for whichever required inputs it can, ahead of the human-input
# pause. Every value it supplies is recorded in context.autofetched_inputs
# with its provenance and is still fully editable by the user before the
# run resumes - this only pre-fills the form, it never removes the human
# checkpoint.
class MarketDataAgent:

    name = "Market Data Agent"

    def run(self, context):

        print(f"\n[{self.name}] Running...")

        if is_vanilla_irs(context.model):
            # No autonomous source for SOFR OIS curve quotes yet - this
            # isn't a ticker-parsing problem (there is no equity ticker for
            # a rate underlying like "SOFR"), it's a missing data source.
            # This is the intended seam for a future read-only Murex
            # Curves API integration (see MUREX_API_ACCESS_REQUEST.md);
            # until then curve_points must be entered manually.
            context.audit_trail.append(
                {
                    "agent": self.name,
                    "warning": "curve_data_unavailable",
                    "reason": "Live SOFR curve data requires a market data source (e.g. the Murex Curves API) that is not yet integrated; curve points must be entered manually.",
                }
            )
            context.autofetched_inputs = {}
            return context

        requested_symbols = {item.get("symbol") for item in (context.inputs or [])}
        fetched = {}

        try:
            ticker = resolve_ticker(context.underlying)
        except ValueError as error:
            context.audit_trail.append(
                {
                    "agent": self.name,
                    "warning": "ticker_not_resolved",
                    "reason": str(error),
                }
            )
            context.autofetched_inputs = fetched
            return context

        for symbol, (description, fetcher) in FETCHERS.items():
            if symbol not in requested_symbols:
                continue

            try:
                value = fetcher(ticker)
            except YFRateLimitError as error:
                context.audit_trail.append(
                    {
                        "agent": self.name,
                        "warning": "rate_limited",
                        "symbol": symbol,
                        "reason": str(error),
                    }
                )
                continue
            except Exception as error:
                context.audit_trail.append(
                    {
                        "agent": self.name,
                        "warning": "autofetch_failed",
                        "symbol": symbol,
                        "reason": str(error),
                    }
                )
                continue

            fetched[symbol] = {"value": value, "source": description, "ticker": ticker}

        context.input_values = {
            **{symbol: data["value"] for symbol, data in fetched.items()},
            **(context.input_values or {}),
        }
        context.autofetched_inputs = fetched

        context.audit_trail.append(
            {
                "agent": self.name,
                "ticker": ticker,
                "autofetched_symbols": list(fetched.keys()),
            }
        )

        return context
