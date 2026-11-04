"""market_feed against replayed provider responses. No network.

The response shapes follow each provider's documented/observed format; the
first live run should be made with `--raw` and these fixtures refreshed from
it if a parser disagrees with what came back."""
import io
import json

import pytest
from openpyxl import Workbook, load_workbook

import market_feed as mf

VAL = "2026-10-22"
from datetime import datetime, timezone
TS = int(datetime(2026, 10, 22, tzinfo=timezone.utc).timestamp())   # 2026-10-22 00:00 UTC


class FakeHttp(mf.Http):
    def __init__(self, routes):
        super().__init__(); self.routes = routes; self.calls = []

    def get_text(self, url, params=None, headers=None, ok_statuses=(200,)):
        self.calls.append((url, params))
        for needle, body in self.routes.items():
            if needle in url + json.dumps(params or {}):
                if isinstance(body, Exception): raise body
                self.raw_log.append({"url": url, "body": json.dumps(body)[:200]})
                return body if isinstance(body, str) else json.dumps(body)
        raise mf.urllib.error.URLError(f"no route for {url} {params}")

    def get_json(self, url, params=None, headers=None):
        return json.loads(self.get_text(url, params, headers))


def routes(**over):
    base = {
        '"symbol": "USD/ZAR"': {"symbol": "USD/ZAR", "close": "18.5012", "timestamp": TS + 36000,
                                 "datetime": "2026-10-22", "is_market_open": True},
        "USDZAR=X": {"chart": {"result": [{"meta": {"regularMarketPrice": 18.4990, "regularMarketTime": TS + 36100}}]}},
        "frankfurter.app": {"amount": 1.0, "base": "USD", "date": "2026-10-22", "rates": {"ZAR": 18.47}},
        '"symbol": "NPN", "exchange": "JSE"': {"symbol": "NPN", "close": "3421.5", "timestamp": TS + 40000, "datetime": "2026-10-22"},
        "chart/NPN.JO": {"chart": {"result": [{"meta": {"regularMarketPrice": 3421.0, "regularMarketTime": TS + 40000}}]}},
        "CurrentMarketRates": [{"Name": "Jibar - 3 months", "Value": 7.333, "Date": "2026-10-22"},
                               {"Name": "SARB Policy Rate", "Value": 7.00, "Date": "2026-10-22"}],
        "fc.yahoo.com": "", "getcrumb": "abc123",
        "options/AAPL": {"optionChain": {"result": [{"expirationDates": [TS + 86400 * 30, TS + 86400 * 150], "options": [{"calls": [
            {"contractSymbol": "AAPL270319C00220000", "strike": 220.0, "impliedVolatility": 0.2711, "lastTradeDate": TS + 50000},
            {"contractSymbol": "AAPL270319C00230000", "strike": 230.0, "impliedVolatility": 0.2588, "lastTradeDate": TS + 50000},
        ]}]}]}},
    }
    base.update(over)
    return base


def providers(http):
    return {"twelvedata": mf.TwelveData(http, api_key="k"), "yahoo": mf.Yahoo(http),
            "frankfurter": mf.Frankfurter(http), "sarb": mf.Sarb(http)}


def test_fx_three_sources_agree_and_the_live_one_is_chosen():
    http = FakeHttp(routes())
    snap = mf.take_snapshot(VAL, fx=["USD/ZAR"], http=http, providers=providers(http))
    obs, why = mf.reconcile(snap.for_subject("spot", "USD/ZAR"), VAL, mf.FX_TOLERANCE)
    assert why is None and obs.provider == "twelvedata" and obs.value == pytest.approx(18.5012)
    assert obs.source().startswith("feed:twelvedata:USD/ZAR@2026-10-22T10:00:00+00:00")


def test_disagreeing_sources_fill_nothing():
    http = FakeHttp(routes(**{"frankfurter.app": {"date": VAL, "rates": {"ZAR": 17.9}}}))
    snap = mf.take_snapshot(VAL, fx=["USD/ZAR"], http=http, providers=providers(http))
    obs, why = mf.reconcile(snap.for_subject("spot", "USD/ZAR"), VAL, mf.FX_TOLERANCE)
    assert obs is None and "sources disagree" in why and "neither used" in why


def test_value_for_another_date_is_not_a_value():
    http = FakeHttp(routes())
    snap = mf.take_snapshot("2026-10-21", fx=["USD/ZAR"], http=http, providers=providers(http))
    obs, why = mf.reconcile(snap.for_subject("spot", "USD/ZAR"), "2026-10-21", mf.FX_TOLERANCE)
    assert obs is None and "another date" in why and "valuation date 2026-10-21" in why


def test_provider_failure_is_recorded_not_raised():
    http = FakeHttp(routes(**{'"symbol": "USD/ZAR"': mf.urllib.error.URLError("refused")}))
    snap = mf.take_snapshot(VAL, fx=["USD/ZAR"], http=http, providers=providers(http))
    td = snap.for_subject("spot", "USD/ZAR")[0]
    assert td.provider == "twelvedata" and td.value is None and "request failed" in td.error
    obs, _ = mf.reconcile(snap.for_subject("spot", "USD/ZAR"), VAL, mf.FX_TOLERANCE)
    assert obs.provider == "yahoo" and obs.delayed


def test_missing_api_key_is_an_error_observation():
    http = FakeHttp(routes())
    td = mf.TwelveData(http, api_key=None)
    import os; os.environ.pop("TWELVEDATA_API_KEY", None)
    assert "TWELVEDATA_API_KEY" in td.fx("USD/ZAR").error


def test_sarb_rates_are_decimal_and_marked_derived():
    http = FakeHttp(routes())
    snap = mf.take_snapshot(VAL, rates=["ZAR", "USD"], http=http, providers=providers(http))
    jibar = snap.for_subject("rate_3m", "ZAR")[0]
    assert jibar.value == pytest.approx(0.07333) and jibar.derived == "published percent / 100"
    assert jibar.as_of_date == VAL
    assert any("USD" in n for n in snap.notes)
    assert snap.for_subject("repo_rate", "ZAR")[0].identifier == "SARB Policy Rate"


def test_implied_volatility_picks_nearest_listed_contract_and_says_so():
    http = FakeHttp(routes())
    snap = mf.take_snapshot(VAL, iv=["AAPL:2027-03-19:228"], http=http, providers=providers(http))
    iv = snap.observations[0]
    assert iv.value == pytest.approx(0.2588)
    assert "AAPL270319C00230000" in iv.derived and "nearest to 228.0" in iv.derived and iv.delayed


def test_snapshot_round_trip_and_hash(tmp_path):
    http = FakeHttp(routes())
    snap = mf.take_snapshot(VAL, fx=["USD/ZAR"], equities=["NPN.JO"], rates=["ZAR"], http=http, providers=providers(http))
    p = tmp_path / "s.json"; p.write_text(snap.to_json())
    again = mf.load_snapshot(p)
    assert again.sha256() == snap.sha256() and len(again.observations) == len(snap.observations)


def template_bytes(rows):
    """A market_data.template()-shaped workbook without importing the framework."""
    cols = ("case_id", "product", "instrument", "currency", "side", "quantity", "trade_price", "valuation_date",
            "settlement_date", "spot", "discount_factor", "dividend_yield", "day_count", "source")
    wb = Workbook(); ws = wb.active; ws.title = "Cases"
    for i, c in enumerate(cols, 1): ws.cell(1, i, c); ws.cell(2, i, "header text")
    for r, row in enumerate(rows, 3):
        for i, c in enumerate(cols, 1): ws.cell(r, i, row.get(c))
    out = io.BytesIO(); wb.save(out); return out.getvalue()


def test_fill_template_fills_blanks_only_and_records_provenance():
    http = FakeHttp(routes())
    snap = mf.take_snapshot(VAL, equities=["NPN.JO"], rates=["ZAR"], http=http, providers=providers(http))
    tpl = template_bytes([
        {"case_id": "c1", "product": "equity_forward", "valuation_date": VAL, "settlement_date": "2027-01-22",
         "source": "side: screen 1"},
        {"case_id": "c2", "product": "equity_forward", "valuation_date": VAL, "settlement_date": "2027-01-22",
         "spot": 3400.0},
    ])
    out, log = mf.fill_template(tpl, snap, {"c1": {"spot": "NPN.JO", "discount_factor": ("ZAR", "rate_3m")},
                                            "c2": {"spot": "NPN.JO"}})
    ws = load_workbook(io.BytesIO(out))["Cases"]
    assert ws["J3"].value == pytest.approx(3421.5)           # spot filled (live source preferred)
    df = ws["K3"].value
    assert df == pytest.approx(1 / (1 + 0.07333 * 92 / 365))   # simple Act/365 derived DF
    src = ws["N3"].value
    assert src.startswith("side: screen 1; spot: feed:twelvedata:NPN.JO@2026-10-22") and "(delayed)" not in src.split(";")[1]
    assert "discount_factor: feed:sarb:Jibar - 3 months@2026-10-22" in src and "[derived: simple rate" in src
    assert ws["J4"].value == 3400.0 and "spot: left as entered" in ws["N4"].value


def test_fill_refuses_when_sources_disagree_and_writes_the_reason():
    http = FakeHttp(routes(**{"frankfurter.app": {"date": VAL, "rates": {"ZAR": 17.9}}}))
    snap = mf.take_snapshot(VAL, fx=["USD/ZAR"], http=http, providers=providers(http))
    tpl = template_bytes([{"case_id": "c1", "product": "equity_forward", "valuation_date": VAL}])
    out, _ = mf.fill_template(tpl, snap, {"c1": {"spot": "USD/ZAR"}})
    ws = load_workbook(io.BytesIO(out))["Cases"]
    assert ws["J3"].value is None and "not filled - sources disagree" in ws["N3"].value


def test_discount_factor_methods():
    df, text = mf.discount_factor_from_rate(0.05, "2026-01-02", "2026-12-31", compounding="continuous")
    assert df == pytest.approx(mf.math.exp(-0.05 * 363 / 365)) and "continuous" in text
