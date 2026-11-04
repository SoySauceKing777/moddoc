"""market_feed against the provider responses recorded on 2026-10-22 (raw.json
from the first live run). These are the real shapes; no network."""
import json, pathlib
import pytest
import market_feed as mf
from test_market_feed import FakeHttp

LIVE = json.loads((pathlib.Path(__file__).parent / "fixtures_live_20261022.json").read_text())
VAL = "2026-10-22"


def live_routes():
    return {
        '"symbol": "USD/ZAR"': LIVE["td_usdzar"], "USDZAR=X": LIVE["y_usdzar"], "from=USD&to=ZAR": LIVE["fr_usdzar"],
        "frankfurter.app/latest": LIVE["fr_usdzar"],
        '"symbol": "NPN", "exchange": "JSE"': {**LIVE["td_aapl"], "symbol": "NPN", "close": "676.50", "currency": "ZAR",
                                               "datetime": VAL, "last_quote_at": 1792676542},
        "chart/NPN.JO": LIVE["y_npn"], '"symbol": "AAPL"': LIVE["td_aapl"], "chart/AAPL": LIVE["y_aapl"],
        "CurrentMarketRates": LIVE["sarb"],
        "fc.yahoo.com": {}, "getcrumb": {},
    }


def providers(http):
    return {"twelvedata": mf.TwelveData(http, api_key="k"), "yahoo": mf.Yahoo(http),
            "frankfurter": mf.Frankfurter(http), "sarb": mf.Sarb(http)}


def test_usdzar_live_twelvedata_and_yahoo_agree_and_ecb_is_refused_by_date():
    http = FakeHttp(live_routes())
    snap = mf.take_snapshot(VAL, fx=["USD/ZAR"], http=http, providers=providers(http))
    obs = snap.for_subject("spot", "USD/ZAR")
    assert [o.provider for o in obs] == ["twelvedata", "yahoo", "frankfurter", "sarb"]
    chosen, why = mf.reconcile(obs, VAL, mf.FX_TOLERANCE)
    assert why is None and chosen.provider == "twelvedata" and chosen.value == pytest.approx(16.51224)
    assert chosen.observed_at == "2026-10-22T13:57:00+00:00"          # last_quote_at, not the day stamp
    # ECB (21 Oct) is in the snapshot but would be excluded; SARB's own 16.4688 is within 0.5% of the others
    assert [o.as_of_date for o in obs] == [VAL, VAL, "2026-10-21", VAL]


def test_naspers_cents_are_converted_to_rand_and_marked_derived():
    http = FakeHttp(live_routes())
    y = mf.Yahoo(http).equity("NPN.JO")
    assert y.value == pytest.approx(676.21) and y.currency == "ZAR" and "ZAc" in y.derived
    td = mf.TwelveData(http, api_key="k").equity("NPN.JO")
    assert td.value == pytest.approx(676.50) and td.identifier == "NPN.JO"
    assert any('"exchange": "JSE"' in json.dumps(p) for _, p in http.calls)
    chosen, why = mf.reconcile([td, y], VAL, mf.EQUITY_TOLERANCE)
    assert why is None and chosen.provider == "twelvedata"


def test_sarb_live_rows_jibar_lag_and_zaronia():
    http = FakeHttp(live_routes())
    rows = mf.Sarb(http).rates()
    by = {o.field: o for o in rows if o.field != "spot"}
    assert by["rate_3m"].value == pytest.approx(0.0725) and by["rate_3m"].as_of_date == "2026-10-21"
    assert by["zaronia_overnight"].value == pytest.approx(0.07102)
    assert by["repo_rate"].identifier == "SARB Policy Rate" and by["repo_rate"].as_of_date == VAL
    assert by["bond_yield_r2030"].value == pytest.approx(0.0804)
    fx = {o.subject: o.value for o in rows if o.field == "spot"}
    assert fx["USD/ZAR"] == pytest.approx(16.4688) and fx["EUR/ZAR"] == pytest.approx(18.511)
    # strict same-day refuses JIBAR; the declared one-day lag accepts it and says so
    assert mf.reconcile([by["rate_3m"]], VAL, 1e-9)[0] is None
    chosen, why = mf.reconcile([by["rate_3m"]], VAL, 1e-9, lag_days=mf.RATE_LAG_DAYS)
    assert why is None and "published for 2026-10-21, used for 2026-10-22" in chosen.derived


def test_yahoo_options_handshake_requests_cookie_then_crumb():
    routes = live_routes()
    routes["options/AAPL"] = {"optionChain": {"result": [{"expirationDates": [1805760000], "options": [{"calls": [
        {"contractSymbol": "AAPL270319C00230000", "strike": 230.0, "impliedVolatility": 0.25, "lastTradeDate": 1792677000}]}]}]}}
    http = FakeHttp(routes)
    iv = mf.Yahoo(http).implied_volatility("AAPL", "2027-03-19", 230)
    urls = [u for u, _ in http.calls]
    assert any("fc.yahoo.com" in u for u in urls) and any("getcrumb" in u for u in urls)
    assert iv.value == pytest.approx(0.25)
