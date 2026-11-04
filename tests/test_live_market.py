"""The most recent market for a validation run: the trade's inputs moved to a
fresh snapshot, every move said, and anything the feed cannot say blocks only
this test - never as the environment, never with a default.

The market date is the date the spot belongs to, not the date the snapshot was
taken: no provider is queried by date, so the newest quote on a holiday or
before an open is an earlier close, and the trade is valued on the date that
quote is for. No network."""
import hashlib
import math
from datetime import date
from pathlib import Path

import pytest

import live_market as lm
import market_feed as mf
from conftest import make_swap_submission
from market_fixtures import TS, FakeHttp, providers, routes

TODAY = date(2026, 10, 22)
BSM = {"valuation_date": "2026-10-12", "expiry_date": "2027-04-16", "day_count": "Actual365Fixed", "currency": "ZAR",
       "spot": 680.0, "strike": 650.0, "volatility": 0.24, "risk_free_rate": 0.0785, "dividend_yield": 0.031,
       "option_type": "call"}
GK = {"valuation_date": "2026-10-12", "expiry_date": "2027-01-15", "delivery_date": "2027-01-19", "day_count": "Actual365Fixed",
      "currency": "ZAR", "spot": 18.4, "strike": 18.5, "volatility": 0.15, "domestic_discount_factor": 0.98,
      "foreign_discount_factor": 0.99, "option_type": "call"}
# What the feed returned on 2026-10-22: Yahoo quotes the JSE in cents, Twelve
# Data's plan does not cover it, and SARB publishes JIBAR a day late.
LIVE = {"chart/NPN.JO": {"chart": {"result": [{"meta": {"currency": "ZAc", "regularMarketPrice": 67490.0,
                                                         "regularMarketTime": TS + 40000}}]}},
        '"symbol": "NPN", "exchange": "JSE"': mf.urllib.error.URLError("HTTP Error 404: Not Found"),
        "CurrentMarketRates": [{"Name": "SARB Policy Rate", "Value": 7.25, "Date": "2026-10-22"},
                               {"Name": "Jibar - 3 months", "Value": 7.25, "Date": "2026-10-21"}]}


def submission(inputs=BSM, adapter="black_scholes_merton", **extra):
    return make_swap_submission(inputs=dict(inputs), specification={"adapter": adapter}, **extra)


def prepare(sub, series, tmp_path, today=TODAY, **over):
    http = FakeHttp(routes(**{**LIVE, **over}))
    return lm.prepare(sub, {"series": series, "by": "Reviewer", "at": "2026-10-22T09:00:00+00:00"},
                      artifacts=tmp_path, sources=providers(http), today=today, http=http)


def moved(plan):
    return {i["input"]: i for i in plan["record"]["inputs"]}


def test_an_equity_option_moves_to_the_live_market_and_says_how(tmp_path):
    plan = prepare(submission(), {"spot": "npn.jo", "rate": "zar_jibar_3m", "volatility": "as_booked"}, tmp_path)
    assert plan["state"] == "ready" and plan["reason"] is None
    inputs, by = plan["inputs"], moved(plan)
    assert inputs["valuation_date"] == "2026-10-22"
    # Cents converted to rand, and said; Twelve Data's refusal is in the snapshot, not a default.
    assert inputs["spot"] == pytest.approx(674.90) and "ZAc" in by["spot"]["derived"] and "/ 100" in by["spot"]["derived"]
    assert by["spot"]["source"].startswith("feed:yahoo:NPN.JO@2026-10-22") and by["spot"]["delayed"]
    # JIBAR fixed the day before, as a continuous rate over its own 92-day term, held flat to expiry.
    term = (date(2027, 1, 21) - date(2026, 10, 21)).days
    assert inputs["risk_free_rate"] == pytest.approx(math.log1p(0.0725 * term / 365) / (term / 365))
    said = by["risk_free_rate"]["derived"]
    assert "fixing 2026-10-21, 1 business day before the market date" in said
    assert "the newest SARB publishes" in said and "held flat" in said and "no ZAR curve" in said
    # What no free source quotes stays as booked, with why.
    assert inputs["volatility"] == 0.24 and inputs["dividend_yield"] == 0.031
    assert {k["input"] for k in plan["record"]["kept_as_booked"]} == {"volatility", "dividend_yield"}


def test_the_snapshot_is_kept_whole_and_hashes_as_recorded(tmp_path):
    plan = prepare(submission(), {"spot": "NPN.JO", "rate": "as_booked", "volatility": "as_booked"}, tmp_path)
    snapshot = plan["record"]["snapshot"]
    path = Path(snapshot["file"])
    assert path.parent == tmp_path / "market" and path.name.startswith("2026-10-22-")
    assert hashlib.sha256(path.read_bytes()).hexdigest() == snapshot["sha256"]
    assert snapshot["version"] == mf.VERSION and {o["provider"] for o in snapshot["observations"]} == {"twelvedata", "yahoo"}
    # The rate kept as booked is not looked up at all.
    assert plan["inputs"]["risk_free_rate"] == BSM["risk_free_rate"]
    assert not any(o["field"] == "rate_3m" for o in snapshot["observations"])


def test_a_day_count_other_than_act365_restates_the_rate(tmp_path):
    plan = prepare(submission({**BSM, "day_count": "Actual360"}), {"spot": "NPN.JO", "rate": "zar_jibar_3m",
                                                                    "volatility": "as_booked"}, tmp_path)
    term = (date(2027, 1, 21) - date(2026, 10, 21)).days
    continuous = math.log1p(0.0725 * term / 365) / (term / 365)
    assert plan["inputs"]["risk_free_rate"] == pytest.approx(continuous * 360 / 365)
    assert "restated on Actual360" in moved(plan)["risk_free_rate"]["derived"]


def test_an_fx_option_takes_the_domestic_rate_from_jibar_and_rolls_the_foreign_factor(tmp_path):
    plan = prepare(submission(GK, "garman_kohlhagen"), {"spot": "USD/ZAR", "rate": "zar_jibar_3m", "volatility": "as_booked"},
                   tmp_path)
    assert plan["state"] == "ready"
    inputs, by = plan["inputs"], moved(plan)
    assert inputs["spot"] == pytest.approx(18.5012) and by["spot"]["agreeing"] == ["yahoo", "frankfurter"]
    term = (date(2027, 1, 21) - date(2026, 10, 21)).days
    continuous = math.log1p(0.0725 * term / 365) / (term / 365)
    left = (date(2027, 1, 19) - TODAY).days
    assert inputs["domestic_discount_factor"] == pytest.approx(math.exp(-continuous * left / 365))
    # No free source for the foreign rate: its booked factor keeps its rate over the shorter term left.
    assert inputs["foreign_discount_factor"] == pytest.approx(0.99 ** (left / (date(2027, 1, 19) - date(2026, 10, 12)).days))
    assert "re-applied over the" in by["foreign_discount_factor"]["derived"]


def test_an_fx_option_with_its_rate_as_booked_rolls_both_factors(tmp_path):
    plan = prepare(submission(GK, "garman_kohlhagen"), {"spot": "USD/ZAR", "rate": "as_booked", "volatility": "as_booked"},
                   tmp_path)
    assert {"domestic_discount_factor", "foreign_discount_factor"} <= set(moved(plan))


@pytest.mark.parametrize("sub,series,why", [
    (submission(GK, "garman_kohlhagen"), {"spot": "EUR/USD", "rate": "as_booked", "volatility": "as_booked"}, "quoted in USD"),
    (submission(GK, "garman_kohlhagen"), {"spot": "NPN.JO", "rate": "as_booked", "volatility": "as_booked"}, "currency pair"),
    (submission({**BSM, "currency": "USD"}), {"spot": "AAPL", "rate": "zar_jibar_3m", "volatility": "as_booked"}, "JIBAR is a ZAR rate"),
    (submission(), {"spot": "NPN JO!", "rate": "as_booked", "volatility": "as_booked"}, "not a symbol"),
    (submission(), {"spot": "NPN.JO", "rate": "as_booked", "volatility": "listed"}, "kept as booked"),
    (submission(), {"spot": "", "rate": "as_booked", "volatility": "as_booked"}, "Name the spot"),
])
def test_a_series_the_trade_cannot_use_is_refused_in_plain_words(sub, series, why):
    with pytest.raises(ValueError, match=why):
        lm.validate_series(sub, series, today=TODAY)


@pytest.mark.parametrize("sub,why", [
    (submission({**BSM, "expiry_date": "2026-10-22"}), "expires on 2026-10-22"),
    (submission(make_swap_submission()["specification"]["inputs"], "fixed_float_irs"), "no free live source"),
    (submission(case_table={"rows": [{"row": 5}]}), "book of cases"),
    (submission({**BSM, "valuation_date": "2026-10-30"}), "after the market date"),
    ({**submission(), "submission_type": "evidence"}, "evidence run"),
])
def test_a_trade_the_free_sources_cannot_test_is_not_offered(sub, why):
    ok, reason = lm.offer(sub, TODAY)
    assert not ok and why in reason


def test_an_option_that_has_since_expired_is_not_applicable_not_blocked(tmp_path):
    plan = prepare(submission({**BSM, "expiry_date": "2026-10-22"}),
                   {"spot": "NPN.JO", "rate": "as_booked", "volatility": "as_booked"}, tmp_path)
    assert plan["state"] == "not_applicable" and plan["reason"].startswith(lm.PREFIX) and "expires" in plan["reason"]
    assert plan["inputs"] is None and plan["record"]["snapshot"] is None


def test_a_weekend_takes_fridays_market():
    assert lm.market_date(date(2026, 10, 24)) == lm.market_date(date(2026, 10, 25)) == date(2026, 10, 23)
    assert lm.market_date(TODAY) == TODAY


def assert_blocked_plainly(plan, *words):
    assert plan["state"] == "blocked" and plan["inputs"] is None
    reason = plan["reason"]
    assert reason.startswith(lm.PREFIX) and all(w in reason for w in words), reason
    # Never the environment (which would withhold the whole report), never the key's name.
    assert not reason.startswith(("Environment:", "Excel was unavailable")) and "TWELVEDATA" not in reason


def quote_dated(seconds, price=67100.0):
    """A Yahoo chart quote `seconds` from the fixture's reference time."""
    return {"chart/NPN.JO": {"chart": {"result": [{"meta": {"currency": "ZAc", "regularMarketPrice": price,
                                                            "regularMarketTime": TS + seconds}}]}}}


def test_the_newest_quote_is_used_and_the_trade_is_valued_on_its_own_date(tmp_path):
    """The rework: a quote from the previous close is current data, not stale
    data, and refusing it would block the test for the market being shut. It is
    used, and the trade is valued on the date it belongs to - so the term is
    never measured from a date the spot is not quoted for."""
    plan = prepare(submission(), {"spot": "NPN.JO", "rate": "as_booked", "volatility": "as_booked"}, tmp_path,
                   **quote_dated(-50000))
    assert plan["state"] == "ready" and plan["reason"] is None
    record = plan["record"]
    assert record["market_date"] == "2026-10-21"          # the newest reading's own date
    assert record["asked_for_date"] == "2026-10-22"       # the date the snapshot was taken for
    assert record["spot_age_business_days"] == 1
    assert plan["inputs"]["valuation_date"] == "2026-10-21"
    by = moved(plan)
    assert by["spot"]["as_of_date"] == "2026-10-21" and by["spot"]["live"] == pytest.approx(671.0)
    assert "the newest date any reading used is quoted for" in by["valuation_date"]["derived"]
    assert "1 business day before the 2026-10-22" in by["valuation_date"]["derived"]
    # The conversion is still the only thing derived about the spot: nothing
    # declares a lag, because the quote is used for its own date.
    assert "ZAc" in by["spot"]["derived"] and "used for" not in by["spot"]["derived"]


def test_a_long_lagged_quote_is_still_used_and_the_lag_reported(tmp_path):
    """No age bars a result. The most recent data there is gets used and the
    trade is valued on its date; how far behind it is, is reported. A lag is a
    fact about the sources, not a fault in the run, and better sources are what
    makes it shrink - refusing to produce a result never does."""
    plan = prepare(submission(), {"spot": "NPN.JO", "rate": "as_booked", "volatility": "as_booked"}, tmp_path,
                   **quote_dated(-10 * 86400))
    assert plan["state"] == "ready", plan["reason"]
    record = plan["record"]
    assert record["market_date"] == "2026-10-12"
    assert record["market_date_lag_business_days"] == 8          # eight trading days behind
    assert plan["inputs"]["valuation_date"] == "2026-10-12"
    assert moved(plan)["spot"]["lag_business_days"] == 0          # it IS the market date
    assert record["snapshot"]["sha256"]


def test_a_result_is_blocked_only_when_no_usable_value_exists(tmp_path):
    """The one thing that still blocks: nothing to use at all."""
    nothing = {"chart/NPN.JO": mf.urllib.error.URLError("refused"),
               '"symbol": "NPN", "exchange": "JSE"': mf.urllib.error.URLError("HTTP Error 404: Not Found")}
    plan = prepare(submission(), {"spot": "NPN.JO", "rate": "as_booked", "volatility": "as_booked"}, tmp_path, **nothing)
    assert_blocked_plainly(plan, "no spot for NPN.JO", "no source returned a value")


def test_a_quote_dated_after_today_is_not_used(tmp_path):
    """The only date rule left: a quote cannot be for a day that has not
    happened. The next most recent reading is used instead."""
    ahead = {"chart/NPN.JO": {"chart": {"result": [{"meta": {"currency": "ZAc", "regularMarketPrice": 99999.0,
                                                             "regularMarketTime": TS + 5 * 86400}}]}},
             '"symbol": "NPN", "exchange": "JSE"': {"symbol": "NPN", "close": "674.9", "currency": "ZAR",
                                                    "timestamp": TS + 40000, "datetime": "2026-10-22"}}
    plan = prepare(submission(), {"spot": "NPN.JO", "rate": "as_booked", "volatility": "as_booked"}, tmp_path, **ahead)
    assert plan["state"] == "ready", plan["reason"]
    assert plan["record"]["market_date"] == "2026-10-22"
    assert moved(plan)["spot"]["live"] == pytest.approx(674.9)    # twelvedata's, not the dated-ahead one


def test_a_quote_before_the_trade_was_booked_blocks(tmp_path):
    """Valuing on a market older than the booked valuation date would reproduce
    a market the trade did not exist in."""
    booked_later = submission({**BSM, "valuation_date": "2026-10-20"})
    plan = prepare(booked_later, {"spot": "NPN.JO", "rate": "as_booked", "volatility": "as_booked"}, tmp_path,
                   **quote_dated(-4 * 86400))
    assert_blocked_plainly(plan, "before the 2026-10-20 the workbook values the trade on",
                           "no market after the trade was booked")


def test_sources_are_reconciled_only_against_others_quoting_the_same_date(tmp_path):
    """Two providers on different dates are not two readings of one market. The
    newest date is chosen first and only its sources are compared, so a Friday
    close and a Monday quote are never held against each other as though they
    disagreed - and the one left out is named rather than hidden."""
    split = {"chart/NPN.JO": {"chart": {"result": [{"meta": {"currency": "ZAc", "regularMarketPrice": 67490.0,
                                                             "regularMarketTime": TS + 40000}}]}},
             '"symbol": "NPN", "exchange": "JSE"': {"symbol": "NPN", "close": "600.0", "currency": "ZAR",
                                                    "timestamp": TS - 50000, "datetime": "2026-10-21"}}
    plan = prepare(submission(), {"spot": "NPN.JO", "rate": "as_booked", "volatility": "as_booked"}, tmp_path, **split)
    # Twelve Data is 12% away from Yahoo, which would break the equity
    # tolerance had the two been compared; they are not, because they are
    # quoting different days.
    assert plan["state"] == "ready", plan["reason"]
    assert plan["record"]["market_date"] == "2026-10-22"
    by = moved(plan)
    assert by["spot"]["live"] == pytest.approx(674.90)
    assert by["spot"]["on_other_dates"] == "twelvedata quotes 2026-10-21"
    assert by["spot"]["agreeing"] == []


def test_business_days_between_counts_what_it_says():
    assert lm.business_days_between(date(2026, 10, 21), date(2026, 10, 22)) == 1
    assert lm.business_days_between(date(2026, 10, 23), date(2026, 10, 26)) == 1   # the weekend is not two days
    assert lm.business_days_between(date(2026, 10, 12), date(2026, 10, 22)) == 8
    assert lm.business_days_between(date(2026, 10, 22), date(2026, 10, 22)) == 0
    assert lm.business_days_between(date(2026, 10, 23), date(2026, 10, 21)) == 0   # never negative


def test_disagreeing_sources_fill_nothing(tmp_path):
    apart = {"USDZAR=X": {"chart": {"result": [{"meta": {"currency": "ZAR", "regularMarketPrice": 19.5,
                                                          "regularMarketTime": TS + 36100}}]}}}
    plan = prepare(submission(GK, "garman_kohlhagen"), {"spot": "USD/ZAR", "rate": "as_booked", "volatility": "as_booked"},
                   tmp_path, **apart)
    assert_blocked_plainly(plan, "sources disagree")


def test_a_spot_far_from_the_booked_one_is_held_for_its_units(tmp_path):
    plan = prepare(submission({**BSM, "spot": 6.80}), {"spot": "NPN.JO", "rate": "as_booked", "volatility": "as_booked"},
                   tmp_path)
    assert_blocked_plainly(plan, "different units", "Confirm how the workbook holds the spot")


def test_a_price_whose_currency_is_not_said_is_set_aside(tmp_path):
    unsaid = {"chart/NPN.JO": mf.urllib.error.URLError("refused"),
              '"symbol": "NPN", "exchange": "JSE"': {"symbol": "NPN", "close": "674.9", "timestamp": TS + 40000, "datetime": "2026-10-22"}}
    plan = prepare(submission(), {"spot": "NPN.JO", "rate": "as_booked", "volatility": "as_booked"}, tmp_path, **unsaid)
    assert_blocked_plainly(plan, "twelvedata set aside", "does not say what currency")


def test_a_jibar_several_days_behind_is_used_with_its_lag_said(tmp_path):
    """The case that blocked a real run. SARB publishes the previous business
    day's closes and may itself be a publication behind, so on a Monday morning
    the newest fixing can be the Thursday before. It is used - the spot still
    sets the market date, because it is the newer reading - and the fixing's own
    lag is reported against it."""
    behind = {"CurrentMarketRates": [{"Name": "Jibar - 3 months", "Value": 7.25, "Date": "2026-10-19"}]}
    plan = prepare(submission(), {"spot": "NPN.JO", "rate": "zar_jibar_3m", "volatility": "as_booked"}, tmp_path,
                   **behind)
    assert plan["state"] == "ready", plan["reason"]
    assert plan["record"]["market_date"] == "2026-10-22"          # the spot is the newest reading
    rate = moved(plan)["risk_free_rate"]
    assert rate["as_of_date"] == "2026-10-19"
    assert rate["lag_business_days"] == 3
    assert "fixing 2026-10-19, 3 business days before the market date" in rate["derived"]
    assert "the newest SARB publishes" in rate["derived"]


def test_a_fixing_newer_than_the_spot_sets_the_market_date(tmp_path):
    """Nothing is refused for being newer than another reading: the newest of
    them IS the market date, and the older one is then the lagged input. That
    is what keeps every reading on or before the date the trade is valued on
    without ever discarding the most recent data."""
    stale_spot = {"chart/NPN.JO": {"chart": {"result": [{"meta": {"currency": "ZAc", "regularMarketPrice": 67490.0,
                                                                  "regularMarketTime": TS - 3 * 86400}}]}},
                  "CurrentMarketRates": [{"Name": "Jibar - 3 months", "Value": 7.25, "Date": "2026-10-21"}]}
    plan = prepare(submission(), {"spot": "NPN.JO", "rate": "zar_jibar_3m", "volatility": "as_booked"}, tmp_path,
                   **stale_spot)
    assert plan["state"] == "ready", plan["reason"]
    assert plan["record"]["market_date"] == "2026-10-21"          # the fixing is the newer reading
    by = moved(plan)
    assert by["spot"]["as_of_date"] == "2026-10-19" and by["spot"]["lag_business_days"] == 2
    assert by["risk_free_rate"]["lag_business_days"] == 0


def test_on_a_monday_fridays_jibar_is_used(tmp_path):
    monday = TS + 4 * 86400
    live = {"chart/NPN.JO": {"chart": {"result": [{"meta": {"currency": "ZAc", "regularMarketPrice": 67490.0,
                                                             "regularMarketTime": monday + 40000}}]}},
            "CurrentMarketRates": [{"Name": "Jibar - 3 months", "Value": 7.25, "Date": "2026-10-23"}]}
    plan = prepare(submission(), {"spot": "NPN.JO", "rate": "zar_jibar_3m", "volatility": "as_booked"}, tmp_path,
                   today=date(2026, 10, 26), **live)
    assert plan["state"] == "ready", plan["reason"]
    assert "fixing 2026-10-23, 1 business day before the market date" in moved(plan)["risk_free_rate"]["derived"]


def test_a_feed_that_breaks_blocks_rather_than_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(mf, "take_snapshot", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("socket gone")))
    plan = prepare(submission(), {"spot": "NPN.JO", "rate": "as_booked", "volatility": "as_booked"}, tmp_path)
    assert_blocked_plainly(plan, "could not be taken", "socket gone")


def test_twelve_data_is_asked_only_where_this_server_has_its_key(monkeypatch):
    http = FakeHttp(routes())
    assert "twelvedata" not in lm.providers(http)
    monkeypatch.setenv("TWELVEDATA_API_KEY", "k")
    assert "twelvedata" in lm.providers(http)


def test_without_twelve_data_the_snapshot_says_so_without_naming_the_key(tmp_path):
    http = FakeHttp(routes(**LIVE))
    sources = {k: v for k, v in providers(http).items() if k != "twelvedata"}
    plan = lm.prepare(submission(), {"series": {"spot": "NPN.JO", "rate": "as_booked", "volatility": "as_booked"}},
                      artifacts=tmp_path, sources=sources, today=TODAY, http=http)
    notes = plan["record"]["snapshot"]["notes"]
    assert plan["state"] == "ready" and any("twelvedata: not configured" in n for n in notes)
    assert not any("TWELVEDATA" in n for n in notes)


def test_the_form_offers_only_what_the_trade_can_use():
    zar, usd = lm.choices(submission()), lm.choices(submission({**BSM, "currency": "USD"}))
    assert [r["key"] for r in zar["rate"]] == ["as_booked", "zar_jibar_3m"] and [r["key"] for r in usd["rate"]] == ["as_booked"]
    assert zar["spot"]["placeholder"] == "NPN.JO" and lm.choices(submission(GK, "garman_kohlhagen"))["spot"]["placeholder"] == "USD/ZAR"
    assert lm.describe({"spot": "NPN.JO", "rate": "zar_jibar_3m", "volatility": "as_booked"}) == \
        "spot NPN.JO; rate from ZAR 3-month JIBAR (SARB); volatility as booked"
