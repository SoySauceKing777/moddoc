"""Replayed provider responses for market_feed and live_market. No network.

The response shapes follow what each provider returned on a live run
(`samples/run_market_feed.bat` with `--raw`); refresh them from one if a
parser disagrees with what comes back."""
import json
from datetime import datetime, timezone

import market_feed as mf

VAL = "2026-10-22"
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
        '"symbol": "USD/ZAR"': {"symbol": "USD/ZAR", "close": "18.5012", "timestamp": TS - 14400,  # bar opened 20:00 UTC the day before
                                 "last_quote_at": TS + 36000, "datetime": "2026-10-22", "is_market_open": True},
        "USDZAR=X": {"chart": {"result": [{"meta": {"currency": "ZAR", "regularMarketPrice": 18.4990, "regularMarketTime": TS + 36100}}]}},
        "frankfurter.app": {"amount": 1.0, "base": "USD", "date": "2026-10-22", "rates": {"ZAR": 18.47}},
        '"symbol": "NPN", "exchange": "JSE"': {"symbol": "NPN", "close": "3421.5", "timestamp": TS + 40000, "datetime": "2026-10-22"},
        "chart/NPN.JO": {"chart": {"result": [{"meta": {"regularMarketPrice": 3421.0, "regularMarketTime": TS + 40000}}]}},
        "CurrentMarketRates": [{"Name": "SARB Policy Rate", "Value": 7.00, "Date": "2026-10-22"},
                               {"Name": "Jibar - 3 months", "Value": 7.333, "Date": "2026-10-22"}],
        "options/AAPL{}": {"optionChain": {"result": [{"expirationDates": [TS + 86400 * 30, TS + 86400 * 150]}]}},
        "options/AAPL{\"date\"": {"optionChain": {"result": [{"options": [{"calls": [
            {"contractSymbol": "AAPL270319C00220000", "strike": 220.0, "impliedVolatility": 0.2711, "lastTradeDate": TS + 50000},
            {"contractSymbol": "AAPL270319C00230000", "strike": 230.0, "impliedVolatility": 0.2588, "lastTradeDate": TS + 50000},
        ]}]}]}},
    }
    base.update(over)
    return base


def providers(http):
    return {"twelvedata": mf.TwelveData(http, api_key="k"), "yahoo": mf.Yahoo(http),
            "frankfurter": mf.Frankfurter(http), "sarb": mf.Sarb(http)}
