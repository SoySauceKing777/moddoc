"""Live market data from free (tier C) providers, as a reviewable snapshot.

    python market_feed.py snapshot --valuation-date 2026-10-22 \
        --fx USD/ZAR EUR/USD --equity AAPL NPN.JO --rates ZAR USD --iv AAPL:2027-03-19:230 \
        --out snapshot.json [--raw raw.json]
    python market_feed.py fill market_data_template.xlsx snapshot.json --out filled.xlsx
    python market_feed.py show snapshot.json

A feed is one more source of market data, under the same rules as the
reviewer's own entries in `market_data.py`: nothing is defaulted, every value
names where it came from and when, a value for the wrong date is not a value,
two sources that disagree fill nothing, and anything derived (a discount
factor from a rate, a volatility from an option chain) says so and how.

The snapshot is immutable evidence - JSON with a SHA-256 - and a pricing run
cites it beside the workbook's own hash. The reviewer still confirms every
cell; the feed only saves them the typing and records the provenance.

Providers (all keyless except Twelve Data; all without SLA):
  twelvedata  FX and equity spot, real-time or delayed by plan.  TWELVEDATA_API_KEY
  yahoo       FX, equity spot (JSE via .JO), US option chains.  Delayed; unofficial.
  frankfurter ECB daily reference FX. One fixing a day, 16:00 CET - a second opinion.
  sarb        SARB "current market rates": 3M JIBAR, repo rate; daily publication.

Only the standard library and openpyxl are used.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, asdict, field
from datetime import date, datetime, timezone

VERSION = "market-feed.v1"
USER_AGENT = "ModDoc-market-feed/1 (+research prototype)"
MINOR_UNITS = {"ZAc": "ZAR", "GBp": "GBP", "ILA": "ILS"}   # exchanges quoting in hundredths
RATE_LAG_DAYS = 1           # SARB publishes JIBAR, NCD and bond closes for the previous day
FX_TOLERANCE = 0.005        # relative: two sources further apart than 0.5% fill nothing
EQUITY_TOLERANCE = 0.01
TIMEOUT = 20


# ---------------------------------------------------------------------------
# Records
# ---------------------------------------------------------------------------

@dataclass
class Observation:
    """One value from one provider. `derived` names the method when the value
    was computed from what the provider gave rather than quoted by it."""
    field: str                    # e.g. "spot", "rate_3m", "implied_volatility"
    subject: str                  # e.g. "USD/ZAR", "NPN.JO", "ZAR JIBAR 3M"
    value: float | None
    provider: str
    identifier: str               # the provider's own symbol / series name
    observed_at: str | None       # ISO timestamp the provider attaches, if any
    as_of_date: str | None        # trading date the value belongs to
    delayed: bool = False
    derived: str | None = None
    unit: str | None = None       # "price", "decimal_rate", "decimal_volatility"
    currency: str | None = None   # as the provider states it, after any minor-unit conversion
    error: str | None = None      # why there is no value

    def source(self) -> str:
        when = self.observed_at or self.as_of_date or "time unknown"
        tag = f"feed:{self.provider}:{self.identifier}@{when}"
        if self.delayed: tag += " (delayed)"
        if self.derived: tag += f" [derived: {self.derived}]"
        return tag


@dataclass
class Snapshot:
    version: str
    valuation_date: str
    taken_at: str
    observations: list = field(default_factory=list)
    notes: list = field(default_factory=list)

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, sort_keys=True)

    def sha256(self) -> str:
        return hashlib.sha256(self.to_json().encode()).hexdigest()

    def for_subject(self, field_name, subject):
        return [o for o in self.observations if o.field == field_name and o.subject == subject]


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

class Http:
    """Tiny GET wrapper so providers are testable with a fake."""
    def __init__(self, raw_log=None):
        import http.cookiejar
        self.raw_log = raw_log if raw_log is not None else []
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def get_text(self, url, params=None, headers=None, ok_statuses=(200,)):
        if params:
            url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
        try:
            with self.opener.open(req, timeout=TIMEOUT) as r:
                body = r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            if e.code in ok_statuses: body = ""
            else: raise
        self.raw_log.append({"url": _redact(url), "body": body[:20000]})
        return body

    def get_json(self, url, params=None, headers=None):
        return json.loads(self.get_text(url, params, headers))


def _redact(url):
    return urllib.parse.urlunsplit(urllib.parse.urlsplit(url)._replace(
        query="&".join(p for p in urllib.parse.urlsplit(url).query.split("&") if not p.startswith("apikey="))))


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _epoch_to_iso(ts):
    try: return datetime.fromtimestamp(int(ts), tz=timezone.utc).isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError): return None


def _epoch_to_date(ts):
    iso = _epoch_to_iso(ts)
    return iso[:10] if iso else None


def _num(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Providers. Each returns Observations and never raises for a missing value:
# a missing value is an Observation with `error` set.
# ---------------------------------------------------------------------------

class TwelveData:
    name = "twelvedata"
    base = "https://api.twelvedata.com"

    def __init__(self, http, api_key=None):
        self.http, self.key = http, api_key or os.environ.get("TWELVEDATA_API_KEY")

    EXCHANGE_SUFFIX = {".JO": "JSE", ".L": "LSE", ".DE": "XETR"}

    def _quote(self, symbol, field_name, subject):
        if not self.key:
            return Observation(field_name, subject, None, self.name, symbol, None, None, error="TWELVEDATA_API_KEY not set")
        params = {"symbol": symbol, "apikey": self.key}
        for suffix, exchange in self.EXCHANGE_SUFFIX.items():
            if symbol.endswith(suffix):
                params = {"symbol": symbol[:-len(suffix)], "exchange": exchange, "apikey": self.key}
        try:
            q = self.http.get_json(f"{self.base}/quote", params)
        except (urllib.error.URLError, json.JSONDecodeError, TimeoutError) as e:
            return Observation(field_name, subject, None, self.name, symbol, None, None, error=f"request failed: {e}")
        if q.get("status") == "error" or "close" not in q:
            return Observation(field_name, subject, None, self.name, symbol, None, None, error=q.get("message") or "no quote in response")
        ts = q.get("last_quote_at") or q.get("timestamp")
        return Observation(field_name, subject, _num(q["close"]), self.name, symbol,
                           _epoch_to_iso(ts), (q.get("datetime") or "")[:10] or _epoch_to_date(ts),
                           delayed=False,  # the plan decides latency; the reviewer's plan note is the record
                           unit="price", currency=q.get("currency"))

    def fx(self, pair):            # "USD/ZAR"
        return self._quote(pair, "spot", pair)

    def equity(self, symbol):
        return self._quote(symbol, "spot", symbol)


class Yahoo:
    """Unofficial, delayed, no key. FX as USDZAR=X; JSE as NPN.JO; US option chains."""
    name = "yahoo"
    chart = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
    options = "https://query2.finance.yahoo.com/v7/finance/options/{symbol}"

    def __init__(self, http):
        self.http = http

    def _chart_quote(self, symbol, field_name, subject):
        try:
            data = self.http.get_json(self.chart.format(symbol=urllib.parse.quote(symbol, safe="=.^-")), {"range": "1d", "interval": "1d"})
            meta = data["chart"]["result"][0]["meta"]
        except (urllib.error.URLError, json.JSONDecodeError, KeyError, IndexError, TypeError, TimeoutError) as e:
            return Observation(field_name, subject, None, self.name, symbol, None, None, error=f"no chart data: {e}")
        ts = meta.get("regularMarketTime")
        price, ccy, derived = _num(meta.get("regularMarketPrice")), meta.get("currency"), None
        if price is not None and ccy in MINOR_UNITS:
            major = MINOR_UNITS[ccy]
            derived = f"quoted in {ccy} (hundredths of {major}); value / 100"
            price, ccy = price / 100.0, major
        return Observation(field_name, subject, price, self.name, symbol, _epoch_to_iso(ts), _epoch_to_date(ts),
                           delayed=True, derived=derived, unit="price", currency=ccy)

    def _crumb(self):
        """Yahoo's options endpoint wants a session cookie and a crumb."""
        if getattr(self, "crumb", None): return self.crumb
        self.http.get_text("https://fc.yahoo.com", ok_statuses=(200, 404))      # sets the cookie
        self.crumb = self.http.get_text("https://query2.finance.yahoo.com/v1/test/getcrumb").strip()
        return self.crumb

    def fx(self, pair):
        return self._chart_quote(pair.replace("/", "") + "=X", "spot", pair)

    def equity(self, symbol):
        return self._chart_quote(symbol, "spot", symbol)

    def implied_volatility(self, symbol, expiry_iso, strike):
        """The quoted IV of the listed contract nearest (expiry >= target, strike nearest).
        Derived: a listed contract is not the workbook's contract."""
        subject = f"{symbol} {expiry_iso} K={strike}"
        try:
            crumb = self._crumb()
            index = self.http.get_json(self.options.format(symbol=symbol), {"crumb": crumb})
            chain = index["optionChain"]["result"][0]
            expiries = sorted(chain.get("expirationDates") or [])
            target = int(datetime.fromisoformat(expiry_iso).replace(tzinfo=timezone.utc).timestamp())
            chosen = next((e for e in expiries if e >= target), None)
            if chosen is None:
                return Observation("implied_volatility", subject, None, self.name, symbol, None, None,
                                   error="no listed expiry on or after the target")
            data = self.http.get_json(self.options.format(symbol=symbol), {"date": chosen, "crumb": crumb})
            opts = data["optionChain"]["result"][0]["options"][0]
            calls = [c for c in opts.get("calls", []) if _num(c.get("impliedVolatility")) and _num(c.get("strike"))]
            if not calls:
                return Observation("implied_volatility", subject, None, self.name, symbol, None, None, error="no calls with an implied volatility")
            best = min(calls, key=lambda c: abs(float(c["strike"]) - float(strike)))
        except (urllib.error.URLError, json.JSONDecodeError, KeyError, IndexError, TypeError, ValueError, TimeoutError) as e:
            return Observation("implied_volatility", subject, None, self.name, symbol, None, None, error=f"option chain unavailable: {e}")
        ts = best.get("lastTradeDate")
        method = (f"quoted IV of listed call {best.get('contractSymbol')} expiring {_epoch_to_date(chosen)} "
                  f"strike {best['strike']} (nearest to {strike}); no interpolation")
        return Observation("implied_volatility", subject, _num(best["impliedVolatility"]), self.name,
                           best.get("contractSymbol") or symbol, _epoch_to_iso(ts), _epoch_to_date(ts),
                           delayed=True, derived=method, unit="decimal_volatility")


class Frankfurter:
    """ECB daily reference rates via frankfurter.app. One fixing per business day."""
    name = "frankfurter"
    base = "https://api.frankfurter.app"

    def __init__(self, http):
        self.http = http

    def fx(self, pair, on=None):
        base, quote = pair.split("/")
        path = on or "latest"
        try:
            data = self.http.get_json(f"{self.base}/{path}", {"from": base, "to": quote})
            value = _num(data["rates"][quote])
        except (urllib.error.URLError, json.JSONDecodeError, KeyError, TypeError, TimeoutError) as e:
            return Observation("spot", pair, None, self.name, pair, None, None, error=f"no ECB rate: {e}")
        return Observation("spot", pair, value, self.name, f"ECB {pair}", None, data.get("date"),
                           delayed=True, derived=None, unit="price")


class Sarb:
    """South African Reserve Bank web API, "current market rates" (daily, keyless).
    Rates are published in percent; JIBAR, NCD, T-bill and bond closes carry the
    previous business day's date, the policy rate and SARB's FX rates today's."""
    name = "sarb"
    base = "https://custom.resbank.co.za/SarbWebApi/WebIndicators"
    RATES = {                                   # exact SARB row name -> field
        "SARB Policy Rate": "repo_rate",
        "Sabor": "sabor_overnight",
        "Zaronia": "zaronia_overnight",         # the ZAR risk-free overnight rate (OIS anchor)
        "Jibar - 3 months": "rate_3m",
        "NCD's - 3 months (closing rates)": "ncd_3m",
        "NCD's - 6 months (closing rates)": "ncd_6m",
        "NCD's - 12 months (closing rates)": "ncd_12m",
        "Treasury bills - 91 day (tender rates)": "tbill_91d",
        "Treasury bills - 182 day (tender rates)": "tbill_182d",
        "Treasury bills - 273 day (tender rates)": "tbill_273d",
        "Treasury bills - 364 day (tender rates)": "tbill_364d",
        "8.00% 2030 (R2030) (closing yields)": "bond_yield_r2030",
        "6.25% 2036 (R209) (closing yields)": "bond_yield_r209",
    }
    FX = {"Rand per US Dollar": "USD/ZAR", "Rand per British Pound": "GBP/ZAR",
          "Rand per Euro": "EUR/ZAR", "Rand per Japanese Yen": "JPY/ZAR"}

    def __init__(self, http):
        self.http = http

    def rates(self):
        try:
            rows = self.http.get_json(f"{self.base}/CurrentMarketRates")
            rows = {str(r.get("Name")): r for r in rows} if isinstance(rows, list) else {}
        except (urllib.error.URLError, json.JSONDecodeError, TimeoutError) as e:
            return [Observation(f, "ZAR", None, self.name, "CurrentMarketRates", None, None, error=f"request failed: {e}")
                    for f in self.RATES.values()]
        out = []
        for row_name, field_name in self.RATES.items():
            r = rows.get(row_name)
            if r is None:
                out.append(Observation(field_name, "ZAR", None, self.name, row_name, None, None,
                                       error="row not present in CurrentMarketRates")); continue
            pct = _num(r.get("Value"))
            out.append(Observation(field_name, "ZAR", pct / 100 if pct is not None else None, self.name, row_name,
                                   None, str(r.get("Date") or "")[:10] or None, derived="published percent / 100",
                                   unit="decimal_rate", currency="ZAR"))
        for row_name, pair in self.FX.items():
            r = rows.get(row_name)
            if r is None: continue
            out.append(Observation("spot", pair, _num(r.get("Value")), self.name, row_name, None,
                                   str(r.get("Date") or "")[:10] or None, delayed=True, unit="price", currency="ZAR"))
        return out


# ---------------------------------------------------------------------------
# Resolution rules
# ---------------------------------------------------------------------------

def reconcile(observations, valuation_date, tolerance, lag_days=0):
    """From several observations of one field, the one value the template may
    carry - or none, with the reason. Rules, in order: a value for another
    date is not a value; sources that disagree beyond tolerance fill nothing;
    a single surviving source is used, delayed flag and all."""
    valued = [o for o in observations if o.value is not None]
    if not valued:
        return None, "no source returned a value: " + "; ".join(f"{o.provider}: {o.error}" for o in observations)
    target = date.fromisoformat(valuation_date)
    def acceptable(o):
        if not o.as_of_date: return False
        age = (target - date.fromisoformat(o.as_of_date)).days
        return 0 <= age <= lag_days
    dated = [o for o in valued if acceptable(o)]
    if not dated:
        return None, ("values are for another date: " +
                      "; ".join(f"{o.provider} {o.as_of_date or 'undated'}" for o in valued) +
                      f" (valuation date {valuation_date})")
    lo, hi = min(o.value for o in dated), max(o.value for o in dated)
    if lo > 0 and (hi - lo) / lo > tolerance:
        return None, ("sources disagree: " + "; ".join(f"{o.provider} {o.value}" for o in dated) +
                      f" (more than {tolerance:.2%} apart) - neither used")
    # Prefer a non-delayed source; otherwise the first.
    chosen = next((o for o in dated if not o.delayed), dated[0])
    if chosen.as_of_date != valuation_date:
        chosen.derived = ((chosen.derived + "; ") if chosen.derived else "") + \
            f"published for {chosen.as_of_date}, used for {valuation_date} (declared lag {lag_days}d)"
    return chosen, None


def discount_factor_from_rate(rate, start_iso, end_iso, day_count="Actual365Fixed", compounding="simple"):
    """A derived discount factor. The method is in the returned text so the
    reviewer can reject it; the framework treats a derived DF as a gap unless
    the adapter accepts one."""
    days = (date.fromisoformat(end_iso) - date.fromisoformat(start_iso)).days
    basis = {"Actual365Fixed": 365.0, "Actual360": 360.0}[day_count]
    t = days / basis
    if compounding == "simple": df = 1.0 / (1.0 + rate * t)
    elif compounding == "continuous": df = math.exp(-rate * t)
    else: raise ValueError(compounding)
    return df, f"{compounding} rate {rate:.6f} over {days}d {day_count}: DF = {df:.8f}"


# ---------------------------------------------------------------------------
# Taking a snapshot
# ---------------------------------------------------------------------------

def take_snapshot(valuation_date, *, fx=(), equities=(), rates=(), iv=(), http=None, providers=None):
    http = http or Http()
    p = providers or {"twelvedata": TwelveData(http), "yahoo": Yahoo(http),
                      "frankfurter": Frankfurter(http), "sarb": Sarb(http)}
    snap = Snapshot(VERSION, valuation_date, _now())
    sarb_rows = p["sarb"].rates() if ("sarb" in p and (fx or any(c.upper() == "ZAR" for c in rates))) else []
    for pair in fx:
        for name in ("twelvedata", "yahoo", "frankfurter"):
            if name in p: snap.observations.append(p[name].fx(pair))
        snap.observations.extend(o for o in sarb_rows if o.field == "spot" and o.subject == pair)
    for sym in equities:
        for name in ("twelvedata", "yahoo"):
            if name in p: snap.observations.append(p[name].equity(sym))
    for ccy in rates:
        if ccy.upper() == "ZAR" and "sarb" in p:
            snap.observations.extend(o for o in sarb_rows if o.field != "spot")
        else:
            snap.notes.append(f"no free rate source configured for {ccy}; supply the curve from the reviewer or a Murex export")
    for spec in iv:
        sym, expiry, strike = spec.split(":")
        if "yahoo" in p: snap.observations.append(p["yahoo"].implied_volatility(sym, expiry, float(strike)))
    return snap


def load_snapshot(path):
    data = json.loads(open(path).read())
    snap = Snapshot(data["version"], data["valuation_date"], data["taken_at"],
                    [Observation(**o) for o in data["observations"]], data.get("notes", []))
    return snap


# ---------------------------------------------------------------------------
# Filling the reviewer's market-data template
# ---------------------------------------------------------------------------

def fill_template(template_bytes, snap, mapping):
    """Fill blank input cells of a `market_data.template()` workbook from a
    snapshot. `mapping` says which subject feeds which case:
        {"<case_id>": {"spot": "NPN.JO", "discount_factor": ("ZAR", "rate_3m")}}
    Only blank cells are filled; every fill is appended to the row's `source`
    column; a cell the rules refuse gets the refusal there instead. Returns
    (xlsx bytes, log)."""
    import io
    from openpyxl import load_workbook
    book = load_workbook(io.BytesIO(template_bytes))
    sheet = book["Cases"]
    headers = [c.value for c in sheet[1]]
    col = {h: i + 1 for i, h in enumerate(headers)}
    log = []
    for row in range(3, sheet.max_row + 1):
        case_id = sheet.cell(row, col["case_id"]).value
        if not case_id or case_id not in mapping: continue
        notes = []
        for field_name, subject in mapping[case_id].items():
            cell = sheet.cell(row, col[field_name])
            if cell.value not in (None, ""):
                notes.append(f"{field_name}: left as entered"); continue
            if field_name == "discount_factor":
                ccy, rate_field = subject
                obs, why = reconcile(snap.for_subject(rate_field, ccy), snap.valuation_date, 1e-9, lag_days=RATE_LAG_DAYS)
                start = sheet.cell(row, col["valuation_date"]).value
                end = sheet.cell(row, col["settlement_date"]).value
                if obs is None: notes.append(f"discount_factor: not filled - {why}")
                elif not (start and end): notes.append("discount_factor: not filled - valuation or settlement date blank")
                else:
                    df, method = discount_factor_from_rate(obs.value, str(start)[:10], str(end)[:10])
                    cell.value = df
                    notes.append(f"discount_factor: {obs.source()} [derived: {method}]")
                continue
            tol = FX_TOLERANCE if "/" in str(subject) else EQUITY_TOLERANCE
            obs, why = reconcile(snap.for_subject(field_name, subject), snap.valuation_date, tol)
            if obs is None: notes.append(f"{field_name}: not filled - {why}")
            else:
                cell.value = obs.value
                notes.append(f"{field_name}: {obs.source()}")
        src = sheet.cell(row, col["source"])
        src.value = "; ".join([s for s in [src.value] if s] + notes)
        log.append((case_id, notes))
    out = io.BytesIO(); book.save(out)
    return out.getvalue(), log


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("snapshot", help="query the providers and write an immutable snapshot")
    s.add_argument("--valuation-date", default=date.today().isoformat())
    s.add_argument("--fx", nargs="*", default=[], help="pairs like USD/ZAR")
    s.add_argument("--equity", nargs="*", default=[], help="symbols like AAPL or NPN.JO")
    s.add_argument("--rates", nargs="*", default=[], help="currencies; only ZAR has a free source")
    s.add_argument("--iv", nargs="*", default=[], help="SYMBOL:YYYY-MM-DD:STRIKE (US listed only)")
    s.add_argument("--out", required=True)
    s.add_argument("--raw", help="also dump every raw response here (for debugging a parser)")
    f = sub.add_parser("fill", help="fill a market_data template from a snapshot")
    f.add_argument("template"); f.add_argument("snapshot"); f.add_argument("--out", required=True)
    f.add_argument("--map", required=True, help='JSON: {"case_id": {"spot": "NPN.JO", "discount_factor": ["ZAR","rate_3m"]}}')
    sh = sub.add_parser("show", help="print a snapshot"); sh.add_argument("snapshot")
    a = ap.parse_args(argv)

    if a.cmd == "snapshot":
        http = Http()
        snap = take_snapshot(a.valuation_date, fx=a.fx, equities=a.equity, rates=a.rates, iv=a.iv, http=http)
        text = snap.to_json()
        open(a.out, "w").write(text)
        if a.raw: open(a.raw, "w").write(json.dumps(http.raw_log, indent=1))
        print(f"snapshot {a.out}  sha256 {snap.sha256()}")
        _print(snap)
    elif a.cmd == "fill":
        snap = load_snapshot(a.snapshot)
        mapping = json.loads(a.map)
        mapping = {k: {f_: (tuple(v) if isinstance(v, list) else v) for f_, v in m.items()} for k, m in mapping.items()}
        out, log = fill_template(open(a.template, "rb").read(), snap, mapping)
        open(a.out, "wb").write(out)
        for case_id, notes in log:
            print(case_id); [print("   ", n) for n in notes]
        print(f"wrote {a.out}; snapshot sha256 {snap.sha256()}")
    elif a.cmd == "show":
        _print(load_snapshot(a.snapshot))


def _print(snap):
    print(f"valuation date {snap.valuation_date}   taken {snap.taken_at}")
    for o in snap.observations:
        val = f"{o.value:.6g}" if o.value is not None else "-"
        ccy = f" {o.currency}" if o.currency and o.unit == "price" else ""
        print(f"  {o.field:20} {o.subject:24} {val:>12}{ccy:4}  {o.source() if o.value is not None else 'ERROR: ' + str(o.error)}")
    for n in snap.notes: print("  note:", n)


if __name__ == "__main__":
    main()
