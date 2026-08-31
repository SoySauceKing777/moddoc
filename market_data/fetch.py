# market_data/fetch.py
#
# Autonomous fetchers for the pricing inputs that the calibration
# methodology already describes as sourceable from live market data
# (see agents/documentation_agent.py's _calibration_methodology_block):
# spot price, risk-free rate, dividend yield and historical volatility.
# Strike and maturity remain contract terms, never fetched here.
#
# Each function raises on failure (unresolvable ticker, no network, no
# data) rather than silently returning a placeholder - callers decide how
# to degrade (fall back to a manual field) and must not pass a fabricated
# number into a pricing calculation.

import functools
import random
import re
import threading
import time
from datetime import datetime, timedelta, timezone

import numpy as np
import yfinance as yf
from yfinance.exceptions import YFRateLimitError

# 13-week Treasury bill discount rate, used as a short-term risk-free rate
# proxy. Quoted by Yahoo Finance in percentage points (e.g. 5.25 = 5.25%).
RISK_FREE_RATE_TICKER = "^IRX"

TRADING_DAYS_PER_YEAR = 252

# Yahoo Finance rate-limits its cookie/crumb endpoint aggressively, and
# yfinance itself has no retry, backoff, or caching for it - one 429 raises
# yfinance.exceptions.YFRateLimitError immediately (see yfinance/data.py).
# The three pieces below add that resilience at the call site: a minimum
# spacing between outbound calls so this process doesn't trip the limit in
# the first place, a short TTL cache so repeated calls for the same
# ticker/args (within one run, or across quick successive runs) don't hit
# Yahoo again, and a conservative retry-with-backoff for when a 429 happens
# anyway. Process-wide (module-level) because yfinance's own session/cookie
# state is a process-wide singleton too, and the web layer keeps one
# long-lived process for its whole lifetime.
_MIN_REQUEST_INTERVAL_SECONDS = 1.5
_CACHE_TTL_SECONDS = 60
_MAX_ATTEMPTS = 3
_BACKOFF_BASE_SECONDS = 3.0

_throttle_lock = threading.Lock()
_last_request_time = 0.0

_cache_lock = threading.Lock()
_cache = {}


def _throttle():
    global _last_request_time
    with _throttle_lock:
        wait = _last_request_time + _MIN_REQUEST_INTERVAL_SECONDS - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_request_time = time.monotonic()


def _resilient(ttl_seconds=_CACHE_TTL_SECONDS):
    """Cache + throttle + retry-on-rate-limit wrapper for Yahoo-backed fetchers.

    Only YFRateLimitError triggers a retry - any other failure (bad ticker,
    no data, a genuine network error) still fails immediately, unchanged.
    """

    def decorator(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            key = (func.__name__, args, tuple(sorted(kwargs.items())))

            with _cache_lock:
                cached = _cache.get(key)
                if cached is not None and cached[1] > time.monotonic():
                    return cached[0]

            last_error = None
            for attempt in range(_MAX_ATTEMPTS):
                _throttle()
                try:
                    value = func(*args, **kwargs)
                except YFRateLimitError as error:
                    last_error = error
                    if attempt < _MAX_ATTEMPTS - 1:
                        delay = _BACKOFF_BASE_SECONDS * (2 ** attempt) + random.uniform(0, 1)
                        time.sleep(delay)
                    continue

                with _cache_lock:
                    _cache[key] = (value, time.monotonic() + ttl_seconds)
                return value

            raise last_error

        return wrapper

    return decorator


def resolve_ticker(underlying: str) -> str:
    """Extract a ticker symbol from a free-text underlying description like
    "Apple Inc (AAPL)". Raises ValueError if none can be found.
    """

    if not underlying:
        raise ValueError("No underlying identified for this run.")

    match = re.search(r"\(([A-Za-z.\-]{1,10})\)\s*$", underlying.strip())

    if not match:
        raise ValueError(f"Could not extract a ticker symbol from underlying '{underlying}'.")

    return match.group(1).upper()


@_resilient()
def fetch_spot_price(ticker: str) -> float:
    """Most recent traded price for `ticker`."""

    try:
        price = yf.Ticker(ticker).fast_info["last_price"]
    except (KeyError, IndexError):
        price = None

    if not price:
        raise ValueError(f"No live price available for '{ticker}'.")

    return float(price)


@_resilient()
def fetch_dividend_yield(ticker: str) -> float:
    """Trailing 12-month dividend yield, computed from actual dividend
    payments rather than the (version-inconsistent) yfinance `info` field:
    sum of dividends paid in the last 365 days, divided by the current
    price. Returns 0.0 for underlyings that pay no dividend.
    """

    handle = yf.Ticker(ticker)
    dividends = handle.dividends

    if dividends is None or dividends.empty:
        return 0.0

    cutoff = datetime.now(timezone.utc) - timedelta(days=365)
    trailing = dividends[dividends.index >= cutoff]

    if trailing.empty:
        return 0.0

    price = fetch_spot_price(ticker)

    return float(trailing.sum() / price)


@_resilient()
def fetch_risk_free_rate() -> float:
    """Annualized risk-free rate proxy from the 13-week Treasury bill yield."""

    history = yf.Ticker(RISK_FREE_RATE_TICKER).history(period="5d")

    if history.empty:
        raise ValueError("No recent risk-free rate data available.")

    last_close = history["Close"].dropna().iloc[-1]

    return float(last_close) / 100.0


@_resilient()
def fetch_historical_volatility(ticker: str, lookback_days: int = 90) -> float:
    """Annualized realized volatility: the standard deviation of daily
    log returns over the trailing `lookback_days`, scaled by sqrt(252).
    This is one of the two calibration approaches already documented for
    this build (the other, implied volatility from listed option prices,
    is out of scope here).
    """

    history = yf.Ticker(ticker).history(period=f"{lookback_days}d")
    closes = history["Close"].dropna()

    if len(closes) < 2:
        raise ValueError(f"Not enough price history for '{ticker}' to estimate volatility.")

    log_returns = np.diff(np.log(closes.values))

    return float(np.std(log_returns, ddof=1) * np.sqrt(TRADING_DAYS_PER_YEAR))
